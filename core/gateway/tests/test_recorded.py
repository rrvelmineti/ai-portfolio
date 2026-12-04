"""Record real responses once, replay them in CI: a miss fails loudly."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_platform_gateway import ToolLoopResult, ToolSpec, run_tool_loop
from ai_platform_gateway.gateway import Gateway
from ai_platform_gateway.providers.base import CompletionRequest
from ai_platform_gateway.recorded import RecordingProvider, ReplayMiss, ReplayProvider, request_key
from ai_platform_gateway.testing import FakeProvider, GatewayFactory, tool_call_completion
from ai_platform_gateway.types import Message

SPEC = ToolSpec(name="best_card", description="d",
                parameters={"type": "object", "required": ["category"],
                            "properties": {"category": {"type": "string"}}})  # fmt: skip


def ask(gateway: Gateway) -> ToolLoopResult:
    return run_tool_loop(
        "Best card for dining?",
        tools=[SPEC],
        execute=lambda _tc: {"best": "x"},
        model="single",
        gateway=gateway,
    )


def request(**kw: object) -> CompletionRequest:
    base: dict[str, object] = {"model": "m", "messages": [Message(role="user", content="q")],
                               "system": "s", "max_tokens": 9, "temperature": 0.0,
                               "timeout_s": 5.0}  # fmt: skip
    base.update(kw)
    return CompletionRequest(**base)  # type: ignore[arg-type]


def test_a_recorded_run_replays_without_the_real_provider(
    make_gateway: GatewayFactory, tmp_path: Path
) -> None:
    live = FakeProvider("a", [tool_call_completion(("best_card", {"category": "dining"}),
                                                   extras={"extra_content": {"sig": "s"}}),
                              "recorded answer"])  # fmt: skip
    recorded = ask(make_gateway([RecordingProvider(live, tmp_path)]))
    replay = ReplayProvider("a", tmp_path)
    assert len(replay) == 2
    replayed = ask(make_gateway([replay]))
    assert replayed.text == recorded.text == "a:recorded answer"
    assert replayed.trace == recorded.trace


def test_a_request_nobody_recorded_fails_loudly_and_is_not_failed_over(
    make_gateway: GatewayFactory, tmp_path: Path
) -> None:
    with pytest.raises(ReplayMiss, match="re-record"):
        ask(make_gateway([ReplayProvider("a", tmp_path)]))


def test_the_key_ignores_extras_and_timeouts_but_not_what_the_model_sees() -> None:
    assert request_key(request()) == request_key(request(timeout_s=99.0))
    assert request_key(request()) != request_key(request(system="other"))
    assert request_key(request()) != request_key(request(tools=(SPEC,)))
    assert request_key(request()) != request_key(request(temperature=0.5))


def test_repeated_recordings_of_one_request_replay_in_order_then_repeat(tmp_path: Path) -> None:
    live = FakeProvider("a", ["first", "second"])
    recorder = RecordingProvider(live, tmp_path)
    recorder.complete(request())
    recorder.complete(request())
    replay = ReplayProvider("a", tmp_path)
    assert [replay.complete(request()).text for _ in range(3)] == [
        "a:first",
        "a:second",
        "a:second",
    ]
    assert recorder.missing_env({}) == []
