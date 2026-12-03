"""The tool loop: restart on another provider, one corrective retry, bounded rounds."""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_platform_gateway import (
    InvalidRequest,
    LoopStats,
    ProviderUnavailable,
    ToolCall,
    ToolError,
    ToolLoopFailed,
    ToolSpec,
    run_tool_loop,
)
from ai_platform_gateway.guards import PassthroughGuard
from ai_platform_gateway.testing import (
    FakeProvider,
    GatewayFactory,
    completion,
    tool_call_completion,
)

BEST = ToolSpec(
    name="best_card",
    description="Rank cards for one category",
    parameters={"type": "object", "required": ["category"],
                "properties": {"category": {"type": "string", "enum": ["dining", "groceries"]}}},
)  # fmt: skip
GOOD: tuple[str, dict[str, Any]] = ("best_card", {"category": "dining"})
BAD: tuple[str, dict[str, Any]] = ("best_card", {})  # missing the required category
SIG: dict[str, Any] = {"extra_content": {"thought_signature": "sig-from-a"}}


class Runner:
    """A tool executor that records what it ran."""

    def __init__(self) -> None:
        self.ran: list[ToolCall] = []

    def __call__(self, tc: ToolCall) -> dict[str, str]:
        self.ran.append(tc)
        return {"best": "card-x", "margin_usd": "4.00"}


def loop(gateway: Any, run: Any = None, **kw: Any) -> Any:  # noqa: ANN401
    kw.setdefault("model", "pair")
    return run_tool_loop("Best card for dining?", tools=[BEST], execute=run or Runner(),
                         gateway=gateway, **kw)  # fmt: skip


def test_a_question_answered_after_one_round_of_tools(make_gateway: GatewayFactory) -> None:
    a = FakeProvider("a", [tool_call_completion(GOOD, extras=SIG), "the answer"])
    run = Runner()
    result = loop(make_gateway([a, FakeProvider("b")]), run)
    assert result.text == "a:the answer" and result.provider == "a"
    assert (result.tool_rounds, result.model_calls, result.restarts) == (1, 2, [])
    assert [(t.name, t.arguments, t.ok) for t in result.trace] == [("best_card", GOOD[1], True)]
    second = a.requests[1].messages  # the question, the tool call, its result
    assert [m.role for m in second] == ["user", "assistant", "tool"]
    assert second[2].text() == json.dumps({"best": "card-x", "margin_usd": "4.00"}, sort_keys=True)
    assert second[1].tool_calls[0].extras == SIG  # echoed to the same provider


def test_gemini_failing_in_round_two_restarts_the_whole_question_on_groq(
    make_gateway: GatewayFactory,
) -> None:
    """Provider `a` answers round 1 with a tool call and signature, then fails in round 2."""
    a = FakeProvider("a", [tool_call_completion(GOOD, extras=SIG),
                           ProviderUnavailable("down", provider="a")])  # fmt: skip
    b = FakeProvider("b", [tool_call_completion(GOOD), "from b"])
    run, stats = Runner(), LoopStats()
    result = loop(make_gateway([a, b]), run, stats=stats)
    assert result.provider == "b" and result.text == "b:from b"
    assert result.restarts == [("a", "AllProvidersFailed")]
    first = b.requests[0].messages  # restarted from the beginning: just the question
    assert [m.role for m in first] == ["user"]
    for request in b.requests:  # a's signature never reaches b
        assert all(tc.extras is None for m in request.messages for tc in m.tool_calls)
        assert all(tc.provider != "a" for m in request.messages for tc in m.tool_calls)
    assert len(run.ran) == 2  # once per attempt; the tools are deterministic
    assert (stats.of("a").dropped, stats.of("a").answered) == (1, 0)
    assert (stats.of("b").dropped, stats.of("b").answered) == (0, 1)
    assert len(a.requests) == 4  # round 1, then the gateway's three tries at round 2
    assert stats.of("a").model_calls == 1  # only answered calls are counted
    assert result.model_calls == 3


def test_a_malformed_call_gets_one_corrective_message_then_the_answer(
    make_gateway: GatewayFactory,
) -> None:
    a = FakeProvider("a", [tool_call_completion(BAD), tool_call_completion(GOOD), "fine"])
    run, stats = Runner(), LoopStats()
    result = loop(make_gateway([a, FakeProvider("b")]), run, stats=stats)
    assert result.text == "a:fine" and result.corrective_retries == {"a": 1}
    assert result.tool_rounds == 1 and len(run.ran) == 1  # the bad call never ran
    note = json.loads(a.requests[1].messages[2].text())["error"]
    assert "category: is required" in note and "valid arguments" in note
    assert stats.of("a").corrective_retries == 1


def test_a_second_malformed_call_drops_the_provider_and_restarts_on_the_next(
    make_gateway: GatewayFactory,
) -> None:
    a = FakeProvider("a", [tool_call_completion(BAD)])  # always malformed
    b = FakeProvider("b", [tool_call_completion(GOOD), "ok"])
    stats = LoopStats()
    result = loop(make_gateway([a, b]), stats=stats)
    assert result.provider == "b" and result.restarts == [("a", "malformed_tool_call")]
    assert result.corrective_retries == {"b": 0}
    assert (stats.of("a").corrective_retries, stats.of("a").dropped) == (1, 1)


def test_when_every_provider_is_dropped_the_answer_fails(make_gateway: GatewayFactory) -> None:
    gateway = make_gateway([FakeProvider("a", [tool_call_completion(BAD)]),
                            FakeProvider("b", [tool_call_completion(BAD)])])  # fmt: skip
    with pytest.raises(ToolLoopFailed) as err:
        loop(gateway)
    assert err.value.restarts == [("a", "malformed_tool_call"), ("b", "malformed_tool_call")]


@pytest.mark.parametrize("bad", [
    ("wire_money", {"x": 1}),
    ("best_card", {"category": "dining", "tip": 1}),
    ("best_card", {"category": "yachts"}),
])  # fmt: skip
def test_unknown_tools_extra_arguments_and_bad_values_are_malformed(
    make_gateway: GatewayFactory, bad: tuple[str, dict[str, Any]]
) -> None:
    a = FakeProvider("a", [tool_call_completion(bad), tool_call_completion(GOOD), "ok"])
    assert loop(make_gateway([a, FakeProvider("b")])).corrective_retries == {"a": 1}


def test_unreadable_json_arguments_count_as_malformed(make_gateway: GatewayFactory) -> None:
    broken = ToolCall(id="c", name="best_card", raw_arguments="{oops", argument_error="not JSON")
    a = FakeProvider("a", [tool_call_completion(broken), tool_call_completion(GOOD), "ok"])
    assert loop(make_gateway([a, FakeProvider("b")])).corrective_retries == {"a": 1}


def test_a_valid_call_in_a_turn_with_a_bad_one_is_not_run(make_gateway: GatewayFactory) -> None:
    a = FakeProvider("a", [tool_call_completion(GOOD, BAD), tool_call_completion(GOOD), "ok"])
    run = Runner()
    loop(make_gateway([a, FakeProvider("b")]), run)
    assert len(run.ran) == 1
    notes = [json.loads(m.text())["error"] for m in a.requests[1].messages if m.role == "tool"]
    assert "another call in this turn was invalid" in notes[0] and "is required" in notes[1]


def test_rounds_are_bounded_then_tools_are_switched_off(make_gateway: GatewayFactory) -> None:
    a = FakeProvider("a", [tool_call_completion(GOOD)])  # asks for tools forever
    b = FakeProvider("b", [tool_call_completion(GOOD), tool_call_completion(GOOD), "done"])
    result = loop(make_gateway([a, b]), max_rounds=2)
    assert [r.tool_choice for r in a.requests] == ["auto", "auto", "none"]
    assert result.restarts == [("a", "tool_rounds_exceeded")]
    assert result.provider == "b" and result.tool_rounds == 2
    assert b.requests[-1].tool_choice == "none"  # the last call must answer in words


def test_a_tool_error_goes_to_the_model_and_the_loop_goes_on(make_gateway: GatewayFactory) -> None:
    def refuse(_tc: ToolCall) -> Any:  # noqa: ANN401
        raise ToolError("unknown card 'zzz'")

    a = FakeProvider("a", [tool_call_completion(GOOD), "sorry, no such card"])
    result = loop(make_gateway([a, FakeProvider("b")]), refuse)
    assert result.text == "a:sorry, no such card" and result.restarts == []
    assert [(t.ok, json.loads(t.result)) for t in result.trace] == [
        (False, {"error": "unknown card 'zzz'"})
    ]


def test_an_empty_answer_restarts_on_the_next_provider(make_gateway: GatewayFactory) -> None:
    b = FakeProvider("b", ["real answer"])
    result = loop(make_gateway([FakeProvider("a", [completion("")]), b]))
    assert result.restarts == [("a", "empty_answer")] and result.provider == "b"


def test_a_bad_request_is_not_retried_elsewhere(make_gateway: GatewayFactory) -> None:
    a = FakeProvider("a", [InvalidRequest("rejected", provider="a")])
    b = FakeProvider("b")
    with pytest.raises(InvalidRequest):
        loop(make_gateway([a, b]))
    assert b.requests == []


def test_cost_tokens_and_latency_are_summed_over_every_call(make_gateway: GatewayFactory) -> None:
    a = FakeProvider("a", [tool_call_completion(GOOD, inp=100, out=20), completion("ok")])
    result = loop(make_gateway([a, FakeProvider("b")]))
    assert (result.input_tokens, result.output_tokens) == (110, 25)  # 100+10, 20+5
    assert result.cost_usd == pytest.approx((110 * 1.0 + 25 * 2.0) / 1e6)
    assert len(result.call_latencies_ms) == 2 and result.latency_ms >= 0


def test_an_unpriced_model_makes_the_answer_cost_unknown(make_gateway: GatewayFactory) -> None:
    c = FakeProvider("c", [tool_call_completion(GOOD), "ok"])
    result = run_tool_loop("q", tools=[BEST], execute=Runner(), model="nocost",
                           gateway=make_gateway([c]))  # fmt: skip
    assert result.cost_usd is None


def test_the_users_text_is_scanned_once_and_later_rounds_skip_the_scan(
    make_gateway: GatewayFactory,
) -> None:
    gateway = make_gateway([FakeProvider("a", [tool_call_completion(GOOD), "ok"]),
                            FakeProvider("b")])  # fmt: skip
    loop(gateway)
    assert isinstance(gateway.guard, PassthroughGuard)
    assert gateway.guard.calls == [
        "before_complete:mask:block",
        "after_complete",
        "before_complete:mask:off",
        "after_complete",
    ]


def test_every_round_shares_one_request_id(make_gateway: GatewayFactory) -> None:
    from ai_platform_gateway import hooks

    seen: list[str] = []
    hooks.on_call_complete.append(lambda r: seen.append(r.request_id))
    a = FakeProvider("a", [tool_call_completion(GOOD), "ok"])
    result = loop(make_gateway([a, FakeProvider("b")]), request_id="rid-1")
    assert seen == ["rid-1", "rid-1"] and result.request_id == "rid-1"
