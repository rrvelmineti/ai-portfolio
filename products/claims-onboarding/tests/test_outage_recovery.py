"""Outage and recovery for outbound webhooks (QA, ADR 0027), against a real HTTP receiver that
goes down and comes back: retries back off, nothing is lost, the outbox drains when the receiver
returns, and an event whose answer was lost is delivered again but acted on once."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import uvicorn
from claims_onboarding.models import OutboxEvent, OutboxStatus
from claims_onboarding.notify import events, subscriptions
from claims_onboarding.notify.delivery import Notifier
from claims_onboarding.notify.receiver import create_app
from claims_onboarding.notify.transport import HttpTransport, TransportError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .conftest import Org
from .test_ui_e2e import e2e_factory  # noqa: F401 - a database that really commits

__all__ = ["e2e_factory"]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class LiveReceiver:
    """The reference receiver served over real HTTP; ``stop`` and ``start`` take it down and
    bring it back on the same port, keeping what it has already received."""

    def __init__(self, secret: str, port: int) -> None:
        self.app = create_app(secret)
        self.port = port
        self.server: uvicorn.Server | None = None
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port,
                                                    log_level="warning"))  # fmt: skip
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                return
            time.sleep(0.05)
        raise RuntimeError("the receiver did not start")

    def stop(self) -> None:
        if self.server and self.thread:
            self.server.should_exit = True
            self.thread.join(timeout=10)

    @property
    def stats(self) -> dict[str, int]:
        stats: dict[str, int] = self.app.state.stats
        return stats

    @property
    def received(self) -> list[dict[str, Any]]:
        got: list[dict[str, Any]] = self.app.state.received
        return got


@pytest.fixture
def receiver(monkeypatch: pytest.MonkeyPatch) -> Iterator[LiveReceiver]:
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "127.0.0.1")  # a local test destination
    r = LiveReceiver("whsec_placeholder", free_port())
    yield r
    r.stop()


def _subscribe(session: Session, org: Org, receiver: LiveReceiver, ingestion: Any) -> Any:  # noqa: ANN401
    sub, secret = subscriptions.create(
        session, org.scope, org.manager, ingestion.file_keys, name="ops",
        url=f"http://127.0.0.1:{receiver.port}/hook")  # fmt: skip
    receiver.app = create_app(secret)  # the receiver verifies with this subscriber's secret
    session.commit()
    return sub


def _notifier(
    factory: sessionmaker[Session],
    ingestion: Any,  # noqa: ANN401
    transport: Any = None,
    sleeps: list[float] | None = None,
) -> Notifier:  # noqa: ANN401
    return Notifier(factory, file_keys=ingestion.file_keys, transport=transport or HttpTransport(),
                    sleep=(sleeps if sleeps is not None else []).append,
                    spawn=lambda fn: None)  # fmt: skip


def _rows(session: Session) -> list[OutboxEvent]:
    session.expire_all()
    return list(session.scalars(select(OutboxEvent).order_by(OutboxEvent.created_at)))


def _make_due(session: Session) -> None:
    for row in _rows(session):
        if row.status == OutboxStatus.PENDING:
            row.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
    session.commit()


def test_a_receiver_outage_backs_off_then_the_outbox_drains_without_duplicates(
    session: Session,
    session_factory: sessionmaker[Session],
    org_a: Org,
    ingestion: Any,  # noqa: ANN401
    receiver: LiveReceiver,
) -> None:
    sub = _subscribe(session, org_a, receiver, ingestion)
    for _ in range(3):
        events.emit_ping(session, org_a.scope, sub)
    session.commit()
    event_ids = sorted(str(r.event_id) for r in _rows(session))
    notifier = _notifier(session_factory, ingestion)

    # 1. the receiver is down: every event fails, stays pending, and waits longer each round
    first = notifier.deliver()
    assert first == {"sent": 0, "retry": 3, "dead": 0}
    rows = _rows(session)
    assert {r.status for r in rows} == {OutboxStatus.PENDING}
    assert all(r.attempts == 3 and r.last_error for r in rows)  # a short code, never a URL
    wait_1 = max(r.next_attempt_at for r in rows) - datetime.now(UTC)
    _make_due(session)
    assert notifier.deliver() == {"sent": 0, "retry": 3, "dead": 0}  # still down: back off more
    rows = _rows(session)
    wait_2 = max(r.next_attempt_at for r in rows) - datetime.now(UTC)
    assert all(r.attempts == 6 for r in rows) and wait_2 > wait_1  # the delay grew
    assert receiver.stats == {"received": 0, "duplicates_ignored": 0}  # nothing got through

    # 2. the receiver is back: the outbox drains, each event once
    receiver.start()
    _make_due(session)
    assert notifier.deliver() == {"sent": 3, "retry": 0, "dead": 0}
    assert {r.status for r in _rows(session)} == {OutboxStatus.SENT}
    delivered = [item["payload"]["id"] for item in receiver.received]
    assert sorted(delivered) == event_ids  # all three, none missing
    assert len(set(delivered)) == 3 and receiver.stats == {"received": 3, "duplicates_ignored": 0}

    # 3. nothing is left to send: running it again changes nothing
    assert notifier.deliver() == {"sent": 0, "retry": 0, "dead": 0}
    assert receiver.stats["received"] == 3


def test_an_event_whose_answer_was_lost_is_resent_but_the_receiver_acts_once(
    session: Session,
    session_factory: sessionmaker[Session],
    org_a: Org,
    ingestion: Any,  # noqa: ANN401
    receiver: LiveReceiver,
) -> None:
    sub = _subscribe(session, org_a, receiver, ingestion)
    receiver.start()
    events.emit_ping(session, org_a.scope, sub)
    session.commit()

    class LostAnswer(HttpTransport):
        """The receiver gets the event, but the sender never hears the 204 (a dropped answer)."""

        posts = 0

        def post(self, url: str, body: bytes, headers: dict[str, str], *, guard: bool,
                 proxy: bool) -> int:  # fmt: skip
            LostAnswer.posts += 1
            status = super().post(url, body, headers, guard=guard, proxy=proxy)
            if LostAnswer.posts == 1:
                assert status == 204  # it was received...
                raise TransportError("timeout")  # ...but the answer was lost
            return status

    notifier = _notifier(session_factory, ingestion, LostAnswer())
    assert notifier.deliver() == {"sent": 1, "retry": 0, "dead": 0}  # resent in the same round
    assert LostAnswer.posts == 2  # the sender delivered the same event twice
    assert receiver.stats == {"received": 1, "duplicates_ignored": 1}  # the receiver acted once
    (row,) = _rows(session)
    assert row.status == OutboxStatus.SENT and row.attempts == 2
    assert len(receiver.received) == 1 and receiver.received[0]["delivery"] == str(row.id)


# ----------------------------------------------- two workers, one event (ADR 0027)


def _committed_subscription(
    factory: sessionmaker[Session],
    ingestion: Any,  # noqa: ANN401
) -> None:
    import uuid

    from ai_platform_auth import Role, TenantScope
    from ai_platform_auth.models import Tenant

    from .conftest import make_user

    with factory() as s:
        tenant = Tenant(id=uuid.uuid4(), slug=f"race-{uuid.uuid4().hex[:6]}", name="Race")
        s.add(tenant)
        s.flush()
        admin = make_user(s, tenant, "adm", Role.ADMIN)
        sub, _ = subscriptions.create(s, TenantScope(tenant.id), admin, ingestion.file_keys,
                                      name="ops", url="http://127.0.0.1:9/hook")  # fmt: skip
        events.emit_ping(s, TenantScope(tenant.id), sub)
        s.commit()


def test_two_workers_never_send_the_same_event_at_the_same_time(
    e2e_factory: sessionmaker[Session],
    ingestion: Any,  # noqa: ANN401, F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The app's startup resend, a kick after commit and the retry command can overlap. The row
    is locked and leased while one worker sends it, so the other leaves it alone."""
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "127.0.0.1")
    _committed_subscription(e2e_factory, ingestion)
    posts: list[float] = []

    class Slow:
        def post(self, url: str, body: bytes, headers: dict[str, str], *, guard: bool,
                 proxy: bool) -> int:  # fmt: skip
            posts.append(time.time())
            time.sleep(0.5)  # long enough for the second worker to arrive mid-send
            return 204

    def worker() -> None:
        _notifier(e2e_factory, ingestion, Slow()).deliver()

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(posts) == 1, "the same event was sent more than once"
    with e2e_factory() as s:
        (row,) = s.scalars(select(OutboxEvent)).all()
        assert row.status == OutboxStatus.SENT and row.attempts == 1


def test_an_event_whose_worker_died_mid_send_is_tried_again_after_the_lease(
    e2e_factory: sessionmaker[Session],
    ingestion: Any,  # noqa: ANN401, F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "127.0.0.1")
    _committed_subscription(e2e_factory, ingestion)
    with e2e_factory() as s:  # a worker took the lease and then died: attempts=1, leased ahead
        row = s.scalars(select(OutboxEvent)).one()
        row.attempts = 1
        row.next_attempt_at = datetime.now(UTC) + timedelta(minutes=5)
        s.commit()

    class Ok:
        calls = 0

        def post(self, url: str, body: bytes, headers: dict[str, str], *, guard: bool,
                 proxy: bool) -> int:  # fmt: skip
            Ok.calls += 1
            return 204

    notifier = _notifier(e2e_factory, ingestion, Ok())
    assert notifier.deliver() == {"sent": 0, "retry": 0, "dead": 0} and Ok.calls == 0  # leased
    with e2e_factory() as s:  # the lease runs out
        row = s.scalars(select(OutboxEvent)).one()
        row.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        s.commit()
    assert notifier.deliver() == {"sent": 1, "retry": 0, "dead": 0} and Ok.calls == 1
