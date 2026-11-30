"""The demo's AI call path and landing page."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from ai_platform_demo.ask import DEMO_MODEL, AskRefused, ask
from ai_platform_demo.landing import GUESTS, guest_logins, render_landing
from ai_platform_demo.usage import DemoLimitReached, UsageCaps, usage_snapshot
from ai_platform_gateway import (
    Gateway,
    GuardrailBlocked,
    PolicyViolation,
    ProviderUnavailable,
)
from ai_platform_gateway.testing import FakeProvider, fake_gateway
from sqlalchemy.orm import Session, sessionmaker

from .conftest import DemoDb

NOW = datetime(2026, 11, 27, 12, tzinfo=UTC)


def _sessions(demo_db: DemoDb) -> sessionmaker[Session]:
    return sessionmaker(bind=demo_db.app_engine(), expire_on_commit=False)


class _Raises:
    """A stand-in gateway whose ``complete`` raises ``exc``."""

    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def complete(self, *_args: Any, **_kwargs: Any) -> None:  # noqa: ANN401
        raise self.exc


def test_ask_uses_the_free_alias_and_counts_the_call(demo_db: DemoDb) -> None:
    factory = _sessions(demo_db)
    gemini = FakeProvider("gemini", ["fine"])
    result = ask(factory, uuid.uuid4(), "What is a claim?", UsageCaps(),
                 gateway=fake_gateway({"gemini": gemini}), now=NOW)  # fmt: skip
    assert result.answer == "gemini:fine" and result.provider == "gemini"
    assert result.usage == {"today": 1, "this_month": 1}
    assert gemini.requests[0].max_tokens == 400


@pytest.mark.parametrize(
    ("exc", "status", "reasons"),
    [
        (GuardrailBlocked("x", reasons=["injection:rules"]), 422, ["injection:rules"]),
        (PolicyViolation("medical", "I can't help with that."), 422, ["topic:medical"]),
        (ProviderUnavailable("down", provider="gemini"), 503, []),
    ],
)
def test_refusals_still_count_the_reservation(
    demo_db: DemoDb, exc: Exception, status: int, reasons: list[str]
) -> None:
    factory = _sessions(demo_db)
    with pytest.raises(AskRefused) as info:
        ask(factory, uuid.uuid4(), "hi", UsageCaps(), gateway=cast(Gateway, _Raises(exc)),
            now=NOW)  # fmt: skip
    assert info.value.status_code == status and info.value.reasons == reasons
    if isinstance(exc, PolicyViolation):
        assert info.value.detail == "I can't help with that."
    with factory() as session:  # the host's compute was spent, so the call counts
        assert usage_snapshot(session, NOW) == {"today": 1, "this_month": 1}


def test_cap_reached_before_any_model_call(demo_db: DemoDb) -> None:
    factory = _sessions(demo_db)
    gemini = FakeProvider("gemini")
    with pytest.raises(DemoLimitReached):
        ask(factory, uuid.uuid4(), "hi", UsageCaps(global_daily=0),
            gateway=fake_gateway({"gemini": gemini}), now=NOW)  # fmt: skip
    assert gemini.requests == []


def test_demo_model_is_the_free_alias() -> None:
    assert DEMO_MODEL == "demo-free"


def test_landing_lists_only_guests() -> None:
    assert {g.username for g in GUESTS} == {
        "demo-viewer",
        "demo-analyst",
        "demo-reviewer",
        "demo-manager",
    }  # ADR 0021; never the admin
    env = {"DEMO_VIEWER_PASSWORD": "viewer-pw-<b>", "DEMO_ADMIN_PASSWORD": "admin-secret-pw"}
    assert [pw for _, pw in guest_logins(env)] == ["viewer-pw-<b>", None, None, None]
    page = render_landing(UsageCaps(), env, usage={"today": 4, "this_month": 9})
    assert "viewer-pw-&lt;b&gt;" in page and "viewer-pw-<b>" not in page  # escaped
    assert "admin-secret-pw" not in page and "demo-admin" not in page
    assert page.count("not available") == 3  # reviewer and manager
    assert "15 per guest per day" in page and "1500 per month" in page
    assert "4 of 60 today" in page
    assert '<option value="demo-viewer">' in page
    assert '<option value="demo-analyst">' not in page  # no password, no option


# ---------------------------------------------------------------- token budgets (Phase 6 follow-up)


def test_demo_chain_matches_the_free_alias_and_gemini_comes_first() -> None:
    from ai_platform_demo.ask import DEMO_CHAIN
    from ai_platform_gateway.config import default_config

    cfg = default_config()
    keys = [e.key for e in cfg.chain(DEMO_MODEL)]
    assert keys == [cfg.chain(alias)[0].key for _, alias in DEMO_CHAIN]
    assert [p for p, _ in DEMO_CHAIN] == ["gemini", "groq"]
    assert keys[0] == "gemini/gemini-3.5-flash-lite"


def test_tokens_are_counted_per_provider(demo_db: DemoDb) -> None:
    from ai_platform_demo.usage import token_snapshot

    factory = _sessions(demo_db)
    gemini = FakeProvider("gemini", ["fine"])  # 100 input + 50 output tokens per call
    ask(factory, uuid.uuid4(), "hi", UsageCaps(), gateway=fake_gateway({"gemini": gemini}),
        now=NOW)  # fmt: skip
    ask(factory, uuid.uuid4(), "hi", UsageCaps(), gateway=fake_gateway({"gemini": gemini}),
        now=NOW)  # fmt: skip
    with factory() as session:
        assert token_snapshot(session, NOW) == {"gemini": 300}


def test_a_provider_out_of_budget_is_skipped_for_the_fallback(demo_db: DemoDb) -> None:
    factory = _sessions(demo_db)
    gemini, groq = FakeProvider("gemini", ["g"]), FakeProvider("groq", ["q"])
    caps = UsageCaps(daily_tokens={"gemini": 10, "groq": 100_000})
    result = ask(factory, uuid.uuid4(), "hi", caps,
                 gateway=fake_gateway({"gemini": gemini, "groq": groq}), now=NOW)  # fmt: skip
    assert result.provider == "groq" and gemini.requests == []


def test_a_failing_provider_falls_back_to_the_next(demo_db: DemoDb) -> None:
    factory = _sessions(demo_db)
    gemini = FakeProvider("gemini", [ProviderUnavailable("busy", provider="gemini")])
    groq = FakeProvider("groq", ["q"])
    result = ask(factory, uuid.uuid4(), "hi", UsageCaps(),
                 gateway=fake_gateway({"gemini": gemini, "groq": groq}), now=NOW)  # fmt: skip
    assert result.provider == "groq"


def test_demo_limit_reached_before_a_provider_429(demo_db: DemoDb) -> None:
    from ai_platform_demo.usage import add_tokens

    factory = _sessions(demo_db)
    with factory() as session, session.begin():
        add_tokens(session, "gemini", 499_900, NOW)
        add_tokens(session, "groq", 179_900, NOW)
    gemini, groq = FakeProvider("gemini"), FakeProvider("groq")
    with pytest.raises(DemoLimitReached) as info:
        ask(factory, uuid.uuid4(), "hi", UsageCaps(),
            gateway=fake_gateway({"gemini": gemini, "groq": groq}), now=NOW)  # fmt: skip
    assert info.value.scope == "tokens_daily"
    assert info.value.message.startswith("Demo limit reached. The demo's free AI providers")
    assert gemini.requests == [] and groq.requests == []
    with factory() as session:  # refused before the call: nothing counted
        assert usage_snapshot(session, NOW) == {"today": 0, "this_month": 0}


def test_token_budgets_from_env() -> None:
    caps = UsageCaps.from_env({"DEMO_AI_TOKENS_DAILY_GROQ": "1000"})
    assert caps.daily_tokens == {"gemini": 500_000, "groq": 1000}
    with pytest.raises(ValueError, match="DEMO_AI_TOKENS_DAILY_GEMINI"):
        UsageCaps.from_env({"DEMO_AI_TOKENS_DAILY_GEMINI": "-1"})
