"""Usage caps: per guest per day, global per day, global per month (as the app role)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from ai_platform_demo.usage import (
    DemoLimitReached,
    UsageCaps,
    reserve_ai_call,
    usage_snapshot,
)
from sqlalchemy.orm import Session, sessionmaker

from .conftest import DemoDb

NOW = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)


def _sessions(demo_db: DemoDb) -> sessionmaker[Session]:
    return sessionmaker(bind=demo_db.app_engine(), expire_on_commit=False)


def _call(factory: sessionmaker[Session], user: uuid.UUID, caps: UsageCaps,
          now: datetime = NOW) -> None:  # fmt: skip
    with factory() as session, session.begin():
        reserve_ai_call(session, user, caps, now)


def test_per_guest_daily_cap_and_nothing_counted_when_refused(demo_db: DemoDb) -> None:
    factory = _sessions(demo_db)
    caps = UsageCaps(per_guest_daily=2, global_daily=10, global_monthly=100)
    alice, bob = uuid.uuid4(), uuid.uuid4()
    _call(factory, alice, caps)
    _call(factory, alice, caps)
    with pytest.raises(DemoLimitReached) as info:
        _call(factory, alice, caps)
    assert info.value.scope == "guest_daily"
    assert info.value.resets_at == datetime(2027, 1, 1, tzinfo=UTC)
    assert info.value.message.startswith("Demo limit reached. You've used today's AI calls")
    _call(factory, bob, caps)  # other guests are unaffected
    with factory() as session:
        assert usage_snapshot(session, NOW) == {"today": 3, "this_month": 3}  # refusal not counted


def test_global_daily_cap(demo_db: DemoDb) -> None:
    factory = _sessions(demo_db)
    caps = UsageCaps(per_guest_daily=5, global_daily=3, global_monthly=100)
    for _ in range(3):
        _call(factory, uuid.uuid4(), caps)
    with pytest.raises(DemoLimitReached) as info:
        _call(factory, uuid.uuid4(), caps)
    assert info.value.scope == "global_daily"
    # a new day starts a new daily count
    _call(factory, uuid.uuid4(), caps, datetime(2027, 1, 1, 0, 5, tzinfo=UTC))


def test_global_monthly_cap_survives_day_changes(demo_db: DemoDb) -> None:
    factory = _sessions(demo_db)
    caps = UsageCaps(per_guest_daily=5, global_daily=5, global_monthly=3)
    for day in (1, 2, 3):
        _call(factory, uuid.uuid4(), caps, datetime(2026, 11, day, 12, tzinfo=UTC))
    with pytest.raises(DemoLimitReached) as info:
        _call(factory, uuid.uuid4(), caps, datetime(2026, 11, 4, 12, tzinfo=UTC))
    assert info.value.scope == "global_monthly"
    assert info.value.resets_at == datetime(2026, 12, 1, tzinfo=UTC)
    assert "this month's" in info.value.message
    _call(factory, uuid.uuid4(), caps, datetime(2026, 12, 1, 0, 1, tzinfo=UTC))


def test_caps_from_env_defaults_overrides_and_validation() -> None:
    assert UsageCaps.from_env({}) == UsageCaps(15, 60, 1500)
    env = {"DEMO_AI_GUEST_DAILY_CAP": "3", "DEMO_AI_DAILY_CAP": "7", "DEMO_AI_MONTHLY_CAP": "99"}
    assert UsageCaps.from_env(env) == UsageCaps(3, 7, 99)
    with pytest.raises(ValueError, match=">= 0"):
        UsageCaps.from_env({"DEMO_AI_DAILY_CAP": "-1"})


def test_zero_cap_disables_ai_calls(demo_db: DemoDb) -> None:
    factory = _sessions(demo_db)
    with pytest.raises(DemoLimitReached, match="global_daily"):
        _call(factory, uuid.uuid4(), UsageCaps(per_guest_daily=5, global_daily=0))


# ---------------------------------------------------------------- rehearsal, clients, status


def test_a_rehearsal_login_has_its_own_bounded_allowance(demo_db: DemoDb) -> None:
    """Rehearsal calls count against the rehearsal caps only: they never use the visitors'
    per-guest or global allowance, and they stop at their own limit."""
    factory = _sessions(demo_db)
    caps = UsageCaps(per_guest_daily=1, global_daily=1, global_monthly=1,
                     rehearsal_daily=3, rehearsal_monthly=100)  # fmt: skip
    me, visitor = uuid.uuid4(), uuid.uuid4()
    for _ in range(3):
        with factory() as session, session.begin():
            reserve_ai_call(session, me, caps, NOW, rehearsal=True)
    with factory() as session, session.begin(), pytest.raises(DemoLimitReached) as info:
        reserve_ai_call(session, me, caps, NOW, rehearsal=True)
    assert info.value.scope == "rehearsal_daily" and "rehearsal allowance" in info.value.message
    with factory() as session:
        assert usage_snapshot(session, NOW) == {"today": 0, "this_month": 0}  # visitors' untouched
    _call(factory, visitor, caps)  # and a visitor still has their one call


def test_the_rehearsal_monthly_bound(demo_db: DemoDb) -> None:
    factory = _sessions(demo_db)
    caps = UsageCaps(rehearsal_daily=100, rehearsal_monthly=2)
    me = uuid.uuid4()
    for day in (1, 2):
        with factory() as session, session.begin():
            reserve_ai_call(session, me, caps, datetime(2026, 12, day, 9, tzinfo=UTC),
                            rehearsal=True)  # fmt: skip
    with factory() as session, session.begin(), pytest.raises(DemoLimitReached) as info:
        reserve_ai_call(session, me, caps, datetime(2026, 12, 3, 9, tzinfo=UTC), rehearsal=True)
    assert info.value.scope == "rehearsal_monthly"
    assert info.value.resets_at == datetime(2027, 1, 1, tzinfo=UTC)


def test_a_guest_may_create_a_few_clients_a_day(demo_db: DemoDb) -> None:
    from ai_platform_demo.usage import reserve_client

    factory = _sessions(demo_db)
    caps = UsageCaps(guest_clients_daily=2)
    alice, bob = uuid.uuid4(), uuid.uuid4()
    for _ in range(2):
        with factory() as session, session.begin():
            reserve_client(session, alice, caps, NOW)
    with factory() as session, session.begin(), pytest.raises(DemoLimitReached) as info:
        reserve_client(session, alice, caps, NOW)
    assert info.value.scope == "guest_clients" and "clients" in info.value.message
    assert info.value.resets_at == datetime(2027, 1, 1, tzinfo=UTC)
    with factory() as session, session.begin():
        reserve_client(session, bob, caps, NOW)  # another guest is unaffected


def test_quota_status_reads_without_counting_and_names_the_tightest_cap(
    demo_db: DemoDb,
) -> None:
    from ai_platform_demo.usage import quota_status

    factory = _sessions(demo_db)
    caps = UsageCaps(per_guest_daily=3, global_daily=10, global_monthly=100)
    me = uuid.uuid4()
    with factory() as session:
        before = quota_status(session, me, caps, now=NOW)
    assert before["remaining"] == 3 and before["binding"] == "guest_daily"
    assert before["exhausted"] is False and before["resets_at"] == "2027-01-01T00:00:00+00:00"
    _call(factory, me, caps)
    _call(factory, me, caps)
    with factory() as session:
        mid = quota_status(session, me, caps, now=NOW)
        again = quota_status(session, me, caps, now=NOW)
    assert mid["remaining"] == 1 and again == mid  # reading is free
    _call(factory, me, caps)
    with factory() as session:
        done = quota_status(session, me, caps, now=NOW)
    assert done["exhausted"] is True and done["binding"] == "guest_daily"


def test_quota_status_for_rehearsal_and_spent_tokens(demo_db: DemoDb) -> None:
    from ai_platform_demo.usage import add_tokens, quota_status

    factory = _sessions(demo_db)
    caps = UsageCaps(rehearsal_daily=5, rehearsal_monthly=50,
                     daily_tokens={"gemini": 10_000, "groq": 10_000})  # fmt: skip
    me = uuid.uuid4()
    with factory() as session:
        status = quota_status(session, me, caps, rehearsal=True, now=NOW)
    assert status["kind"] == "rehearsal" and status["remaining"] == 5
    with factory() as session, session.begin():
        add_tokens(session, "gemini", 9_500, NOW)
        add_tokens(session, "groq", 9_500, NOW)
    with factory() as session:
        spent = quota_status(session, me, caps, rehearsal=True, now=NOW)
    # calls are left but no provider can take one: the screens must say so
    assert spent["exhausted"] is True and spent["binding"] == "tokens_daily"


def test_the_caps_read_their_settings_from_the_environment() -> None:
    caps = UsageCaps.from_env({
        "DEMO_AI_REHEARSAL_DAILY_CAP": "7", "DEMO_CLIENT_GUEST_DAILY_CAP": "2",
                               "DEMO_AI_REHEARSAL_MONTHLY_CAP": "70",
                               "DEMO_REHEARSAL_USERS": "me, you"})  # fmt: skip
    assert (caps.rehearsal_daily, caps.rehearsal_monthly, caps.guest_clients_daily) == (7, 70, 2)
    assert caps.rehearsal_users == ("me", "you")
    default = UsageCaps.from_env({})
    assert (default.rehearsal_daily, default.rehearsal_monthly, default.guest_clients_daily) == (
        40, 400, 5)  # fmt: skip
    assert default.rehearsal_users == ("demo-rehearsal",)
