"""Every AI call a hosted demo makes counts against the caps, not only /demo/ask's."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from ai_platform_common.context import request_context
from ai_platform_demo.metering import SYSTEM_USER, estimate, install_metering, uninstall_metering
from ai_platform_demo.usage import DemoLimitReached, UsageCaps, token_snapshot, usage_snapshot
from ai_platform_gateway import CallRefused, PreCall
from ai_platform_gateway.testing import FakeProvider, completion, fake_gateway
from sqlalchemy.orm import Session, sessionmaker

from .conftest import DemoDb


@pytest.fixture
def factory(demo_db: DemoDb) -> Iterator[sessionmaker[Session]]:
    yield sessionmaker(bind=demo_db.app_engine(), expire_on_commit=False)
    uninstall_metering()


def test_calls_and_tokens_are_counted_and_reserved_calls_skipped(
    factory: sessionmaker[Session],
) -> None:
    install_metering(factory, UsageCaps(per_guest_daily=5, global_daily=5, global_monthly=50))
    install_metering(factory, UsageCaps(per_guest_daily=5, global_daily=5, global_monthly=50))
    gem = FakeProvider("gemini", [completion("a", 100, 20), completion("b", 7, 3)])
    gw = fake_gateway({"gemini": gem})
    user = uuid.uuid4()
    with request_context("req-meter", user_id=user):
        gw.complete("classify this", "gemini-35-flash-lite")
        gw.complete("already counted", "gemini-35-flash-lite", metadata={"demo_reserved": True})
    with factory() as s:
        assert usage_snapshot(s)["today"] == 1  # installed twice, still counted once
        assert token_snapshot(s) == {"gemini": 120}


def test_a_cap_refuses_before_anything_is_sent(factory: sessionmaker[Session]) -> None:
    install_metering(factory, UsageCaps(per_guest_daily=1, global_daily=5, global_monthly=50))
    gem = FakeProvider("gemini", [completion("a"), completion("b")])
    gw = fake_gateway({"gemini": gem})
    gw.complete("first", "gemini-35-flash-lite")  # no signed-in user: the system subject
    with pytest.raises(DemoLimitReached) as info:
        gw.complete("second", "gemini-35-flash-lite")
    assert isinstance(info.value, CallRefused) and info.value.scope == "guest_daily"
    assert len(gem.requests) == 1


def test_token_budget_is_checked_with_an_estimate(factory: sessionmaker[Session]) -> None:
    caps = UsageCaps(daily_tokens={"gemini": 100, "groq": 0})
    install_metering(factory, caps)
    gw = fake_gateway({"gemini": FakeProvider("gemini", [completion("a")])})
    with pytest.raises(DemoLimitReached) as info:
        gw.complete("x" * 30, "gemini-35-flash-lite", max_tokens=400)
    assert info.value.scope == "tokens_daily"
    assert estimate(PreCall("a", 400, 30, {})) == 10 + 300 + 400
    assert SYSTEM_USER.int == 0
