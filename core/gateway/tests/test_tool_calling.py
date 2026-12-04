"""Tool calling in the gateway: adapters, pinning, argument checks (ADR 0035)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from ai_platform_gateway import ProviderUnavailable
from ai_platform_gateway.errors import AllProvidersFailed, InvalidRequest, NotSupported
from ai_platform_gateway.providers.anthropic import AnthropicProvider
from ai_platform_gateway.providers.base import CompletionRequest
from ai_platform_gateway.providers.bedrock import BedrockProvider
from ai_platform_gateway.providers.gemini import GeminiProvider
from ai_platform_gateway.providers.openai import parse_tool_call, to_chat_message
from ai_platform_gateway.testing import FakeProvider, GatewayFactory, tool_call_completion
from ai_platform_gateway.tools import validate_call, validate_value
from ai_platform_gateway.types import Message, ToolCall, ToolSpec

BEST = ToolSpec(
    name="best_card",
    description="Rank cards",
    parameters={
        "type": "object",
        "properties": {
            "category": {"type": "string", "enum": ["dining", "groceries"]},
            "amount": {"type": "number", "minimum": 0},
        },
        "required": ["category", "amount"],
    },
)


def call(args: dict[str, Any] | None = None, **kw: Any) -> ToolCall:
    return ToolCall(id="c", name=kw.pop("name", "best_card"), arguments=args or {}, **kw)


# ---- the gateway


def test_tool_calls_come_back_stamped_with_the_provider(make_gateway: GatewayFactory) -> None:
    a = FakeProvider(
        "a",
        [
            tool_call_completion(
                ("best_card", {"category": "dining", "amount": 5}),
                extras={"extra_content": {"sig": "s"}},
            )
        ],
    )
    result = make_gateway([a]).complete("q", "single", tools=[BEST])
    assert [(c.name, c.provider) for c in result.tool_calls] == [("best_card", "a")]
    assert result.tool_calls[0].extras == {"extra_content": {"sig": "s"}}
    assert a.requests[0].tools == (BEST,) and a.requests[0].tool_choice == "auto"


def test_tools_cannot_be_combined_with_a_response_schema(make_gateway: GatewayFactory) -> None:
    from pydantic import BaseModel

    class Out(BaseModel):
        x: int

    gateway = make_gateway([FakeProvider("a")])
    with pytest.raises(InvalidRequest, match="cannot be combined"):
        gateway.complete("q", "single", tools=[BEST], response_schema=Out)
    with pytest.raises(InvalidRequest, match="unique"):
        gateway.complete("q", "single", tools=[BEST, BEST])


def test_a_conversation_with_tool_calls_is_pinned_to_the_provider_that_made_them(
    make_gateway: GatewayFactory,
) -> None:
    a = FakeProvider("a", [ProviderUnavailable("down", provider="a")])
    b = FakeProvider("b", ["never"])
    made = call({"category": "dining", "amount": 1}, provider="a")
    messages = [
        Message(role="user", content="q"),
        Message(role="assistant", content="", tool_calls=[made]),
        Message(role="tool", tool_call_id="c", content="{}"),
    ]
    with pytest.raises(AllProvidersFailed):  # no failover to b: its extras would be wrong
        make_gateway([a, b]).complete(messages, "pair", tools=[BEST])
    assert b.requests == []


def test_only_providers_limits_the_chain(make_gateway: GatewayFactory) -> None:
    a, b = FakeProvider("a"), FakeProvider("b")
    result = make_gateway([a, b]).complete("q", "pair", only_providers=["b"])
    assert result.provider == "b" and a.requests == []
    with pytest.raises(InvalidRequest, match="no entry"):
        make_gateway([a, b]).complete("q", "pair", only_providers=["zzz"])


def test_tool_calls_from_two_providers_cannot_share_a_conversation(
    make_gateway: GatewayFactory,
) -> None:
    messages = [
        Message(role="user", content="q"),
        Message(role="assistant", content="", tool_calls=[call(provider="a"), call(provider="b")]),
    ]
    with pytest.raises(InvalidRequest, match="more than one provider"):
        make_gateway([FakeProvider("a")]).complete(messages, "single")
    with pytest.raises(InvalidRequest, match="not allowed"):
        make_gateway([FakeProvider("a")]).complete(
            [messages[0], Message(role="assistant", content="", tool_calls=[call(provider="a")])],
            "single", only_providers=["b"],
        )  # fmt: skip


@pytest.mark.parametrize("provider", [AnthropicProvider(client=MagicMock()),
                                      BedrockProvider(client_factory=MagicMock())])  # fmt: skip
def test_adapters_without_tool_calling_are_skipped(provider: Any) -> None:  # noqa: ANN401
    request = CompletionRequest("m", [Message(role="user", content="q")], None, 10, 0.0, 5.0,
                                tools=(BEST,))  # fmt: skip
    with pytest.raises(NotSupported, match="tool calling"):
        provider.complete(request)
    tool_turn = CompletionRequest("m", [Message(role="tool", content="{}", tool_call_id="c")],
                                  None, 10, 0.0, 5.0)  # fmt: skip
    with pytest.raises(NotSupported):
        provider.complete(tool_turn)


# ---- the OpenAI-compatible adapter (Gemini and Groq)


class _SdkCall:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data

    def model_dump(self, exclude_none: bool = False) -> dict[str, Any]:
        return self.data


def _client(message: Any, usage: Any = None) -> MagicMock:  # noqa: ANN401
    client = MagicMock()
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="tool_calls")],
        usage=usage or SimpleNamespace(prompt_tokens=7, completion_tokens=3),
    )  # fmt: skip
    return client


def test_the_adapter_sends_tools_and_parses_calls_with_their_extras() -> None:
    sdk_call = _SdkCall({"id": "x1", "type": "function", "index": 0,
                         "function": {"name": "best_card",
                                      "arguments": '{"category": "dining", "amount": 12}'},
                         "extra_content": {"google": {"thought_signature": "sig"}}})  # fmt: skip
    client = _client(SimpleNamespace(content=None, tool_calls=[sdk_call]))
    done = GeminiProvider(client=client).complete(
        CompletionRequest(
            "m",
            [Message(role="user", content="q")],
            "sys",
            50,
            0.0,
            5.0,
            tools=(BEST,),
            tool_choice="required",
        )  # fmt: skip
    )
    sent = client.chat.completions.create.call_args.kwargs
    assert sent["tool_choice"] == "required"
    assert sent["tools"][0]["function"]["name"] == "best_card"
    assert sent["tools"][0]["function"]["parameters"]["required"] == ["category", "amount"]
    (tc,) = done.tool_calls
    assert (tc.id, tc.name, tc.arguments) == (
        "x1",
        "best_card",
        {"category": "dining", "amount": 12},
    )
    assert tc.extras == {"extra_content": {"google": {"thought_signature": "sig"}}}
    assert done.text == "" and (done.input_tokens, done.output_tokens) == (7, 3)


@pytest.mark.parametrize(
    ("raw", "why"), [("{not json", "not valid JSON"), ("[1, 2]", "not a JSON object")]
)
def test_unreadable_arguments_become_an_argument_error_not_a_crash(raw: str, why: str) -> None:
    tc = parse_tool_call({"id": "c", "function": {"name": "best_card", "arguments": raw}}, 0)
    assert tc.arguments == {} and tc.raw_arguments == raw and why in (tc.argument_error or "")
    assert validate_call(tc, [BEST]) == [f"best_card: {tc.argument_error}"]


def test_a_missing_id_and_empty_arguments_get_defaults() -> None:
    tc = parse_tool_call({"function": {"name": "card_details"}}, 3)
    assert (tc.id, tc.arguments, tc.argument_error) == ("call_3", {}, None)


def test_extras_go_back_only_to_the_provider_that_made_them() -> None:
    made = call({"category": "dining", "amount": 1}, provider="gemini", raw_arguments='{"x": 1}',
                extras={"extra_content": {"sig": "s"}})  # fmt: skip
    turn = Message(role="assistant", content="", tool_calls=[made])
    own = to_chat_message(turn, "gemini")["tool_calls"][0]
    assert own["extra_content"] == {"sig": "s"} and own["function"]["arguments"] == '{"x": 1}'
    other = to_chat_message(turn, "groq")["tool_calls"][0]
    assert "extra_content" not in other
    assert to_chat_message(Message(role="tool", tool_call_id="c", content="{}"), "groq") == {
        "role": "tool", "tool_call_id": "c", "content": "{}"}  # fmt: skip


# ---- argument checks


def test_a_valid_call_has_no_problems() -> None:
    assert validate_call(call({"category": "dining", "amount": 12.5}), [BEST]) == []
    assert validate_call(call({"category": "dining", "amount": 12}), [BEST]) == []


@pytest.mark.parametrize(("args", "expect"), [
    ({"category": "dining"}, "amount: is required"),
    ({"category": "dining", "amount": 1, "tip": 2}, "tip: is not a known argument"),
    ({"category": "yachts", "amount": 1}, "is not one of"),
    ({"category": "dining", "amount": "12"}, "expected number"),
    ({"category": "dining", "amount": True}, "expected number"),
    ({"category": "dining", "amount": -1}, "below the minimum"),
])  # fmt: skip
def test_a_bad_call_says_what_is_wrong(args: dict[str, Any], expect: str) -> None:
    assert any(expect in p for p in validate_call(call(args), [BEST]))


def test_an_unknown_tool_name_lists_the_real_ones() -> None:
    (problem,) = validate_call(call(name="wire_money"), [BEST])
    assert "wire_money" in problem and "best_card" in problem


def test_nested_arrays_and_objects_are_checked() -> None:
    schema = {
        "type": "object",
        "required": ["lines"],
        "properties": {
            "lines": {
                "type": "array",
                "minItems": 1,
                "maxItems": 2,
                "items": {
                    "type": "object",
                    "required": ["amount"],
                    "properties": {"amount": {"type": "number", "maximum": 10}},
                },
            }
        },
    }
    assert validate_value({"lines": [{"amount": 5}]}, schema, "w") == []
    assert validate_value({"lines": []}, schema, "w") == ["w.lines: needs at least 1 items"]
    assert "at most 2" in validate_value({"lines": [{"amount": 1}] * 3}, schema, "w")[0]
    problems = validate_value({"lines": [{"amount": 99}, {}]}, schema, "w")
    assert any("above the maximum" in p for p in problems)
    assert any("w.lines[1].amount: is required" in p for p in problems)
