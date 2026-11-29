"""Before-call hooks: every completion is shown to them first, and they can refuse it."""

from __future__ import annotations

import pytest
from ai_platform_gateway import CallRefused, PreCall, before_call
from ai_platform_gateway.testing import FakeProvider, completion, fake_gateway


def test_before_call_hooks_see_each_completion_and_can_refuse_it() -> None:
    seen: list[PreCall] = []
    p = FakeProvider("anthropic", [completion("ok"), completion("ok")])
    gw = fake_gateway({"anthropic": p})
    before_call.append(seen.append)
    try:
        gw.complete("hello", system="be brief", max_tokens=50, metadata={"x": 1})
        assert seen[0].alias == "default" and seen[0].max_tokens == 50
        assert seen[0].input_chars == len("hello") + len("be brief") and seen[0].metadata == {
            "x": 1
        }

        def refuse(_pre: PreCall) -> None:
            raise CallRefused("over the cap")

        before_call.append(refuse)
        with pytest.raises(CallRefused, match="over the cap") as info:
            gw.complete("hello again")
        assert info.value.message == "over the cap"
        assert len(p.requests) == 1  # the refused call never reached a provider
    finally:
        before_call.clear()
