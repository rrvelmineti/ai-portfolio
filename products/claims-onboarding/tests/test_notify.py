"""Notifications (Phase 7a; ADR 0017): payloads carry counts and links only, Slack and
GitHub requests, HMAC signatures, retries and backoff, startup resend, redirects, SSRF,
secrets never logged, tenant isolation and roles."""

from __future__ import annotations

import hmac
import http.server
import json
import logging
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from ai_platform_auth.models import AuditLog
from claims_onboarding import service
from claims_onboarding.app import create_app
from claims_onboarding.demo_story import corrected_file
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.letters import service as letters
from claims_onboarding.models import FileStatus, OutboxEvent, OutboxStatus
from claims_onboarding.notify import delivery, events, sign, subscriptions
from claims_onboarding.notify.config import NotifyConfig
from claims_onboarding.notify.delivery import Notifier
from claims_onboarding.notify.receiver import create_app as create_receiver
from claims_onboarding.notify.transport import HttpTransport, TransportError
from claims_onboarding.rules import service as rules
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, PASSWORD, Org
from .letter_helpers import (
    PROFILES,
    at_rules_run,
    ingest_mapped,
    original_pii_values,
    week1_entries,
)
from .notify_helpers import (
    GITHUB_TOKEN,
    SLACK_URL,
    SUBSCRIBER_URL,
    FakeTransport,
    ReceiverTransport,
)
from .test_letters import blocker_file

CLIENT1 = next(pair for pair in week1_entries() if pair[1]["client"] == 1)


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SLACK_WEBHOOK_URL", SLACK_URL)
    monkeypatch.setenv("GITHUB_DISPATCH_REPO", "rrvelmineti/ai-portfolio")
    monkeypatch.setenv("GITHUB_DISPATCH_TOKEN", GITHUB_TOKEN)
    monkeypatch.setenv("APP_BASE_URL", "https://claims.example.org/")
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "127.0.0.1")


def make_notifier(
    session_factory: sessionmaker[Session],
    ingestion: Ingestion,
    transport: Any,
    sleeps: list[float] | None = None,
) -> Notifier:  # noqa: ANN401
    return Notifier(session_factory, file_keys=ingestion.file_keys, transport=transport,
                    sleep=(sleeps if sleeps is not None else []).append,
                    spawn=lambda fn: None)  # fmt: skip


def outbox(session: Session, org: Org | None = None) -> list[OutboxEvent]:
    session.expire_all()
    stmt = select(OutboxEvent).order_by(OutboxEvent.created_at, OutboxEvent.destination)
    if org is not None:
        stmt = stmt.where(OutboxEvent.tenant_id == org.tenant.id)
    return list(session.scalars(stmt))


# ---------------------------------------------------------------- signatures


def test_a_signature_verifies_only_for_the_same_secret_body_and_time() -> None:
    body = b'{"type":"file.live"}'
    header = sign.sign("whsec_one", body, timestamp=1_000_000)
    assert sign.verify("whsec_one", header, body, now=1_000_000)
    assert not sign.verify("whsec_two", header, body, now=1_000_000)  # wrong secret
    assert not sign.verify("whsec_one", header, body + b" ", now=1_000_000)  # altered body
    forged = header.replace("t=1000000", "t=1000001")  # a changed timestamp invalidates it
    assert not sign.verify("whsec_one", forged, body, now=1_000_001)
    zeros = "0" * 64
    for bad in (
        header + "\n",
        None,
        "",
        "garbage",
        "t=1,v1=zz",
        f"t=,v1={zeros}",
        f"v1={zeros}",
        f"t=1000000,v1={zeros}",
        header.upper(),
        header + ",x=1",
    ):
        assert not sign.verify("whsec_one", bad, body, now=1_000_000)


def test_the_replay_window_is_five_minutes_either_way() -> None:
    body = b"{}"
    header = sign.sign("s", body, timestamp=10_000)
    assert sign.TOLERANCE_SECONDS == 300
    assert sign.verify("s", header, body, now=10_000 + 300)  # the edge is still fine
    assert not sign.verify("s", header, body, now=10_000 + 301)  # a replay, too late
    assert sign.verify("s", header, body, now=10_000 - 300)
    assert not sign.verify("s", header, body, now=10_000 - 301)  # from the future


def test_the_signature_is_compared_in_constant_time(monkeypatch: pytest.MonkeyPatch) -> None:
    used: list[tuple[str, str]] = []
    real = hmac.compare_digest

    def spy(a: Any, b: Any) -> bool:  # noqa: ANN401
        used.append((str(a), str(b)))
        return bool(real(a, b))

    monkeypatch.setattr(hmac, "compare_digest", spy)
    header = sign.sign("s", b"x", timestamp=5)
    assert sign.verify("s", header, b"x", now=5) and len(used) == 1
    assert not sign.verify("s", sign.sign("other", b"x", timestamp=5), b"x", now=5)
    assert len(used) == 2


def test_the_receiver_accepts_good_signatures_and_refuses_the_rest() -> None:
    clock = [1_000.0]
    app = create_receiver("whsec_rx", clock=lambda: clock[0])
    client = TestClient(app)
    body = json.dumps({"type": "ping", "id": "1"}).encode()
    good = {sign.HEADER: sign.sign("whsec_rx", body, timestamp=1_000), "X-Claims-Event": "ping"}
    assert client.post("/hook", content=body, headers=good).status_code == 204
    assert client.post("/hook", content=body).status_code == 401  # no signature
    assert client.post("/hook", content=body + b"x", headers=good).status_code == 401
    assert client.post("/hook", content=body, headers={
        sign.HEADER: sign.sign("another", body, timestamp=1_000)}).status_code == 401  # fmt: skip
    clock[0] = 1_000 + 301  # the same, valid request replayed after the window
    assert client.post("/hook", content=body, headers=good).status_code == 401
    assert [r["event"] for r in client.get("/received").json()] == ["ping"]
    with pytest.raises(RuntimeError, match="WEBHOOK_SECRET"):
        create_receiver("")


# ---------------------------------------------------------------- the whole flow


def test_events_carry_counts_and_links_only_and_reach_every_destination(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, org_b: Org,
    ingestion: Ingestion, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    caplog.set_level(logging.DEBUG)
    root, entry = CLIENT1
    sub, secret = subscriptions.create(session, org_a.scope, org_a.manager, ingestion.file_keys,
                                       name="ops", url=SUBSCRIBER_URL)  # fmt: skip
    other, _ = subscriptions.create(session, org_b.scope, org_b.manager, ingestion.file_keys,
                                    name="theirs", url=SUBSCRIBER_URL)  # fmt: skip
    first = at_rules_run(session, org_a, ingestion, root, entry, code="NWH")
    letters.draft(session, org_a.scope, org_a.analyst, first.id)
    letters.approve(session, org_a.scope, org_a.manager, first.id)
    name, data = corrected_file(PROFILES[1], entry)
    second = ingest_mapped(session, org_a, ingestion, root, entry, code="NWH", filename=name,
                           data=data, previous=first)  # fmt: skip
    rules.run_rules(session, org_a.scope, org_a.analyst, second.id, ingestion.file_keys)
    service.transition(session, org_a.scope, org_a.analyst, second.id, FileStatus.READY_FOR_SIGNOFF)
    service.sign_off(session, org_a.scope, org_a.manager, second.id, approve=True)

    rows = outbox(session)
    assert {r.tenant_id for r in rows} == {org_a.tenant.id}  # org B's subscriber saw nothing
    assert {r.subscription_id for r in rows if r.destination == "signed"} == {sub.id}
    assert other.id not in {r.subscription_id for r in rows}
    kinds = sorted((r.event_type, r.destination) for r in rows)
    assert kinds == sorted([
        ("file.received", "slack"), ("file.received", "signed"),
        ("file.issues_sent", "slack"), ("file.issues_sent", "github"),
        ("file.issues_sent", "signed"),
        ("file.received", "slack"), ("file.received", "signed"),
        ("file.ready_for_signoff", "slack"), ("file.ready_for_signoff", "signed"),
        ("file.live", "slack"), ("file.live", "signed"),
    ])  # fmt: skip

    transport = FakeTransport()
    counts = make_notifier(session_factory, ingestion, transport).deliver()
    assert counts == {"sent": 11, "retry": 0, "dead": 0}
    assert all(r.status == OutboxStatus.SENT for r in outbox(session))

    # every payload is the allow-listed fields, with plain values
    for r in rows:
        assert set(r.payload) <= events.PAYLOAD_KEYS, r.payload
        assert all(isinstance(v, str | int | None) for v in r.payload.values())
    issues = next(r.payload for r in rows if r.event_type == "file.issues_sent")
    assert issues["client_code"] == "NWH" and issues["failed_blockers"] > 0
    assert issues["link"] == f"https://claims.example.org/ui/rules?file={first.id}"

    # nothing about the file's contents reaches any destination: no value, heading or rule text
    everything = "\n".join(c.body.decode() for c in transport.calls)
    for value in original_pii_values(root, entry):
        assert value not in everything, value
    for word in (
        "required",
        "exactly 10 digits",
        "claim_id",
        "member_id",
        "Clm_Nbr",
        "Subscriber Ref",
    ):
        assert word not in everything, word

    slack = [c for c in transport.calls if c.url == SLACK_URL]
    assert len(slack) == 5 and all(set(json.loads(c.body)) == {"text"} for c in slack)
    assert (slack[0].guard, slack[0].proxy) == (False, True)
    text = json.loads(slack[1].body)["text"]
    assert text.startswith("Claims onboarding: NWH file 1: issues sent (") and "<https://" in text

    (dispatch,) = [c for c in transport.calls if "api.github.com" in c.url]
    assert dispatch.url == ("https://api.github.com/repos/rrvelmineti/ai-portfolio/actions/"
                            "workflows/claims-followup.yml/dispatches")  # fmt: skip
    assert dispatch.headers["Authorization"] == f"Bearer {GITHUB_TOKEN}"
    body = json.loads(dispatch.body)
    assert set(body) == {"ref", "inputs"} and body["ref"] == "main"
    assert set(body["inputs"]) == {"client_code", "file_id", "failed_blockers", "failed_warnings",
                                   "failed_rows", "link"}  # fmt: skip
    assert body["inputs"]["client_code"] == "NWH" and body["inputs"]["file_id"] == str(first.id)

    signed = [c for c in transport.calls if c.url == SUBSCRIBER_URL.replace("&", "&")]
    assert len(signed) == 5 and all((c.guard, c.proxy) == (True, False) for c in signed)
    for c in signed:
        assert sign.verify(secret, c.headers[sign.HEADER], c.body)
        assert c.headers["X-Claims-Event"] in events.EVENT_TYPES and c.headers["X-Claims-Delivery"]

    # nothing secret in the logs, the audit log or the rows
    logged = caplog.text + "\n".join(str(a.details) for a in session.scalars(select(AuditLog)))
    logged += "\n".join(f"{r.last_error} {r.payload}" for r in outbox(session))
    for secret_text in (SLACK_URL, "slackSENTINELtoken", "T0SENTINEL", GITHUB_TOKEN, secret,
                        "SENTINELpath", "SENTINELquery"):  # fmt: skip
        assert secret_text not in logged, secret_text
    assert SUBSCRIBER_URL.encode() not in bytes(sub.credentials_enc)  # sealed at rest
    assert secret.encode() not in bytes(sub.credentials_enc)


def test_a_subscriber_gets_only_the_events_it_asked_for_and_not_when_disabled(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.delenv("SLACK_WEBHOOK_URL")
    monkeypatch.delenv("GITHUB_DISPATCH_TOKEN")
    sub, _ = subscriptions.create(session, org_a.scope, org_a.manager, ingestion.file_keys,
                                  name="live-only", url=SUBSCRIBER_URL,
                                  subscribed=[events.ISSUES_SENT])  # fmt: skip
    file = blocker_file(session, org_a)
    letters.draft(session, org_a.scope, org_a.analyst, file.id)
    letters.approve(session, org_a.scope, org_a.manager, file.id)
    assert [r.event_type for r in outbox(session)] == ["file.issues_sent"]
    subscriptions.update(session, org_a.scope, org_a.manager, sub.id, enabled=False)
    transport = FakeTransport()
    counts = make_notifier(session_factory, ingestion, transport).deliver()
    assert counts == {"sent": 0, "retry": 0, "dead": 1} and transport.calls == []  # gone: dead
    assert outbox(session)[0].last_error == "subscription_gone"
    with pytest.raises(Exception, match="events must be some of"):
        subscriptions.update(session, org_a.scope, org_a.manager, sub.id, subscribed=["bogus"])


def test_nothing_is_queued_when_nothing_is_configured(
    session: Session, org_a: Org, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("SLACK_WEBHOOK_URL", "GITHUB_DISPATCH_TOKEN"):
        monkeypatch.delenv(name)
    blocker_file(session, org_a)
    assert outbox(session) == []


def test_config_accepts_only_the_real_slack_host_and_a_valid_repo() -> None:
    ok = NotifyConfig.from_env({"SLACK_WEBHOOK_URL": SLACK_URL})
    assert ok.slack_enabled and SLACK_URL not in repr(ok)  # secrets stay out of repr
    for bad in (
        "http://hooks.slack.com/services/T/B/x",
        "https://evil.example/services/T/B/x",
        "https://hooks.slack.com.evil.example/services/T/B/x",
        "https://user:pw@hooks.slack.com/services/T/B/x",
        "https://hooks.slack.com/other",
    ):
        assert not NotifyConfig.from_env({"SLACK_WEBHOOK_URL": bad}).slack_enabled
    base = {"GITHUB_DISPATCH_TOKEN": "t", "GITHUB_DISPATCH_REPO": "owner/repo"}
    assert NotifyConfig.from_env(base).github_enabled
    for bad_repo in ("owner", "../etc/passwd", "a/b/c", "owner/repo?x=1"):
        assert not NotifyConfig.from_env({**base, "GITHUB_DISPATCH_REPO": bad_repo}).github_enabled
    assert not NotifyConfig.from_env({**base, "GITHUB_DISPATCH_WORKFLOW": "x.sh"}).github_enabled
    assert not NotifyConfig.from_env({"GITHUB_DISPATCH_REPO": "owner/repo"}).github_enabled


# ---------------------------------------------------------------- retries and failures


def one_event(session: Session, org: Org, monkeypatch: pytest.MonkeyPatch) -> OutboxEvent:
    """A single pending Slack event."""
    monkeypatch.delenv("GITHUB_DISPATCH_TOKEN")
    file = blocker_file(session, org)
    letters.draft(session, org.scope, org.analyst, file.id)
    letters.approve(session, org.scope, org.manager, file.id)
    *earlier, last = outbox(session)  # (the file's "received" event is not what's under test)
    for row in earlier:
        session.delete(row)
    session.flush()
    return last


def test_a_failing_delivery_is_retried_with_backoff_then_succeeds(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    row = one_event(session, org_a, monkeypatch)
    sleeps: list[float] = []
    transport = FakeTransport(script=[500, TransportError("timeout"), 204])
    assert make_notifier(session_factory, ingestion, transport, sleeps).deliver() == {
        "sent": 1, "retry": 0, "dead": 0}  # fmt: skip
    assert sleeps == list(delivery.QUICK_DELAYS) == [1.0, 4.0]  # waited longer each time
    session.refresh(row)
    assert (row.status, row.attempts, row.last_error, row.last_status) == ("sent", 3, None, 204)
    assert row.sent_at is not None


def test_a_still_failing_event_waits_and_gives_up_after_the_maximum(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    row = one_event(session, org_a, monkeypatch)
    notifier = make_notifier(session_factory, ingestion, FakeTransport(default=503))
    assert notifier.deliver() == {"sent": 0, "retry": 1, "dead": 0}
    session.refresh(row)
    assert (row.status, row.attempts, row.last_error) == ("pending", 3, "http_503")
    assert row.next_attempt_at > datetime.now(UTC) + timedelta(minutes=1)
    assert notifier.deliver() == {"sent": 0, "retry": 0, "dead": 0}  # not due yet: left alone
    for expected in (6, 9):
        row.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        session.flush()
        notifier.deliver()
        session.refresh(row)
        assert row.attempts == expected
    assert row.status == OutboxStatus.DEAD  # 9 tries, past the maximum of 8
    assert notifier.deliver() == {"sent": 0, "retry": 0, "dead": 0}  # and never picked up again


@pytest.mark.parametrize(("answer", "outcome", "tries", "error"), [
    (400, "dead", 1, "http_400"), (404, "dead", 1, "http_404"), (302, "dead", 1, "redirect"),
    (429, "retry", 3, "http_429"), (408, "retry", 3, "http_408"), (500, "retry", 3, "http_500"),
    (TransportError("host_refused"), "dead", 1, "host_refused"),
    (TransportError("tls_error"), "retry", 3, "tls_error"),
])  # fmt: skip
def test_which_failures_are_final(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    monkeypatch: pytest.MonkeyPatch, answer: Any, outcome: str, tries: int, error: str,  # noqa: ANN401
) -> None:  # fmt: skip
    row = one_event(session, org_a, monkeypatch)
    transport = FakeTransport(
        default=answer if isinstance(answer, int) else 0,
        script=[answer] * 3 if isinstance(answer, Exception) else [],
    )
    counts = make_notifier(session_factory, ingestion, transport).deliver()
    assert counts[outcome] == 1 and len(transport.calls) == tries
    session.refresh(row)
    assert row.last_error == error


def test_an_unexpected_error_in_delivery_never_reaches_the_caller(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    row = one_event(session, org_a, monkeypatch)
    transport = FakeTransport(script=[RuntimeError(f"boom {SLACK_URL}")])
    notifier = make_notifier(session_factory, ingestion, transport)
    assert notifier.deliver() == {"sent": 0, "retry": 0, "dead": 0}  # swallowed, not raised
    session.refresh(row)
    assert row.status == OutboxStatus.PENDING  # still there to be retried


def test_a_failed_delivery_does_not_block_the_workflow(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.delenv("GITHUB_DISPATCH_TOKEN")
    transport = FakeTransport(default=500)
    notifier = Notifier(session_factory, file_keys=ingestion.file_keys, transport=transport,
                        sleep=lambda _s: None, spawn=lambda fn: fn())  # fmt: skip
    file = blocker_file(session, org_a)
    letters.draft(session, org_a.scope, org_a.analyst, file.id)
    session.commit()
    with TestClient(create_app(session_factory, ingestion=ingestion, notifier=notifier)) as http:
        token = http.post(
            "/auth/login",
            data={
                "username": f"{org_a.tenant.slug}/{org_a.manager.username}",
                "password": PASSWORD,
            },
        ).json()["access_token"]
        approved = http.post(f"/files/{file.id}/letter/approve",
                             headers={"Authorization": f"Bearer {token}"})  # fmt: skip
    assert approved.status_code == 200
    session.refresh(file)
    assert file.status == FileStatus.ISSUES_SENT  # the workflow went through
    assert {r.status for r in outbox(session)} == {"pending"}  # the notices will be retried


def test_pending_events_are_resent_when_the_app_starts(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    row = one_event(session, org_a, monkeypatch)
    session.commit()
    assert row.status == OutboxStatus.PENDING  # written, never delivered (the app was down)
    transport = FakeTransport()
    notifier = Notifier(session_factory, file_keys=ingestion.file_keys, transport=transport,
                        sleep=lambda _s: None, spawn=lambda fn: fn())  # fmt: skip
    with TestClient(create_app(session_factory, ingestion=ingestion, notifier=notifier)):
        pass  # starting the app is all it takes
    assert len(transport.calls) == 1 and transport.calls[0].url == SLACK_URL
    session.refresh(row)
    assert row.status == OutboxStatus.SENT


def test_delivery_starts_when_the_transaction_commits() -> None:
    engine = create_engine("sqlite://")
    factory = sessionmaker(bind=engine)
    kicked: list[Any] = []
    notifier = Notifier(factory, spawn=lambda fn: kicked.append(fn))  # noqa: PLW0108
    notifier.install()
    with factory() as s:
        s.info["notify_ids"] = ["abc"]
        s.commit()
    assert len(kicked) == 1  # after the commit
    with factory() as s:
        s.info["notify_ids"] = ["def"]
        s.execute(text("select 1"))
        s.rollback()  # a rolled-back change is never announced
        s.commit()
    assert len(kicked) == 1


# ---------------------------------------------------------------- the real transport


class _Hits:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, str], bytes]] = []


@pytest.fixture
def local_server() -> Iterator[tuple[str, _Hits, list[int]]]:
    """A tiny HTTP server: answers with the next status in the list (default 204)."""
    hits, statuses = _Hits(), [204]

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            hits.requests.append((self.path, dict(self.headers), body))
            status = statuses[0]
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_a: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", hits, statuses
    server.shutdown()


def test_the_real_transport_posts_and_never_follows_a_redirect(
    local_server: tuple[str, _Hits, list[int]],
) -> None:
    base, hits, statuses = local_server
    transport = HttpTransport()
    assert transport.post(f"{base}/hook", b'{"a":1}', {"Content-Type": "application/json"},
                          guard=True, proxy=False) == 204  # fmt: skip
    statuses[0] = 302
    assert transport.post(f"{base}/hook", b"{}", {}, guard=True, proxy=False) == 302
    assert [p for p, _h, _b in hits.requests] == ["/hook", "/hook"]  # /elsewhere never requested


def test_a_subscriber_url_inside_the_network_is_refused_at_delivery(
    local_server: tuple[str, _Hits, list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    base, hits, _ = local_server
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "")  # the allowance is gone
    with pytest.raises(TransportError) as info:
        HttpTransport().post(f"{base}/hook", b"{}", {}, guard=True, proxy=False)
    assert info.value.code == "host_refused" and hits.requests == []  # never connected
    for url in ("ftp://example.org/x", "not a url", "https:///nohost"):
        with pytest.raises(TransportError) as bad:
            HttpTransport().post(url, b"{}", {}, guard=True, proxy=False)
        assert bad.value.code == "bad_url"


def test_connection_errors_are_codes_not_messages() -> None:
    port = _free_port()
    with pytest.raises(TransportError) as info:
        HttpTransport().post(f"http://127.0.0.1:{port}/secretpath", b"{}", {}, guard=True,
                             proxy=False)  # fmt: skip
    assert info.value.code == "connect_error" and "secretpath" not in str(info.value)


def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_end_to_end_to_a_local_server_with_a_verifiable_signature(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    local_server: tuple[str, _Hits, list[int]], monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    base, hits, statuses = local_server
    monkeypatch.delenv("SLACK_WEBHOOK_URL")
    monkeypatch.delenv("GITHUB_DISPATCH_TOKEN")
    _, secret = subscriptions.create(session, org_a.scope, org_a.manager, ingestion.file_keys,
                                     name="local", url=f"{base}/hook")  # fmt: skip
    file = blocker_file(session, org_a)
    letters.draft(session, org_a.scope, org_a.analyst, file.id)
    letters.approve(session, org_a.scope, org_a.manager, file.id)
    notifier = Notifier(session_factory, file_keys=ingestion.file_keys, sleep=lambda _s: None,
                        spawn=lambda fn: None)  # fmt: skip
    assert notifier.deliver()["sent"] == 2  # received + issues_sent (the real transport)
    (_, headers, body), (_, _h2, _b2) = hits.requests
    assert sign.verify(secret, headers[sign.HEADER], body)
    assert json.loads(body)["type"] == "file.received"
    assert time.time() - json.loads(json.dumps(0)) > 0  # (clock sanity)
    del statuses


# ---------------------------------------------------------------- API: roles, tenants, SSRF


@pytest.fixture
def http_client(
    ingestion: Ingestion,
    session_factory: sessionmaker[Session],
    session: Session,
    org_a: Org,
    org_b: Org,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    session.commit()
    notifier = make_notifier(session_factory, ingestion, FakeTransport())
    with TestClient(create_app(session_factory, ingestion=ingestion, notifier=notifier)) as c:
        yield c


def login(c: TestClient, org: Org, user: Any) -> dict[str, str]:  # noqa: ANN401
    r = c.post("/auth/login", data={"username": f"{org.tenant.slug}/{user.username}",
                                    "password": PASSWORD})  # fmt: skip
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_webhook_api_roles_tenants_secrets_and_ssrf(
    http_client: TestClient, session: Session, org_a: Org, org_b: Org
) -> None:
    c = http_client
    admin, analyst = login(c, org_a, org_a.manager), login(c, org_a, org_a.analyst)
    viewer, other = login(c, org_a, org_a.viewer), login(c, org_b, org_b.manager)
    body = {"name": "ops", "url": SUBSCRIBER_URL, "events": ["file.live", "file.issues_sent"]}
    for who in (analyst, viewer):
        assert c.post("/webhooks", json=body, headers=who).status_code == 403
        assert c.get("/webhooks", headers=who).status_code == 403
    made = c.post("/webhooks", json=body, headers=admin)
    assert made.status_code == 201, made.text
    created = made.json()
    assert created["secret"].startswith("whsec_") and created["host"] == "127.0.0.1"
    assert created["events"] == ["file.live", "file.issues_sent"]
    assert SUBSCRIBER_URL not in made.text and "SENTINEL" not in made.text  # no URL echoed
    listed = c.get("/webhooks", headers=admin)
    assert [w["name"] for w in listed.json()] == ["ops"]
    assert "secret" not in listed.json()[0] and created["secret"] not in listed.text
    assert c.post("/webhooks", json=body, headers=admin).status_code == 409  # same name
    wid = created["id"]
    assert c.get("/webhooks", headers=other).json() == []  # org B sees none of org A's
    assert c.patch(f"/webhooks/{wid}", json={"enabled": False}, headers=other).status_code == 404
    assert c.post(f"/webhooks/{wid}/test", headers=other).status_code == 404
    off = c.patch(f"/webhooks/{wid}", json={"enabled": False}, headers=admin)
    assert off.status_code == 200 and off.json()["enabled"] is False
    assert c.patch(f"/webhooks/{wid}", json={"events": ["nope"]}, headers=admin).status_code == 409
    # the same address rules as watch folders
    for url in ("https://localhost/x", "https://10.1.2.3/x", "http://169.254.169.254/latest",
                "https://[::1]/x", "ftp://example.org/x", "https://u:p@example.org/x",
                "https://example.org/x#frag", "http://example.org/x"):  # fmt: skip
        r = c.post("/webhooks", json={"name": f"n-{abs(hash(url))}", "url": url}, headers=admin)
        assert r.status_code == 422, (url, r.text)
        assert url not in r.text
    assert len(c.get("/webhooks", headers=admin).json()) == 1  # nothing stored for the refusals


def test_the_test_ping_reaches_the_receiver_and_verifies(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    session.commit()
    receiver_secret: list[str] = []
    receiver = TestClient(create_receiver("placeholder"))
    transport = ReceiverTransport(receiver)

    # the receiver learns the secret the API returns (as a real subscriber would)
    notifier = make_notifier(session_factory, ingestion, transport)
    with TestClient(create_app(session_factory, ingestion=ingestion, notifier=notifier)) as c:
        admin = login(c, org_a, org_a.manager)
        made = c.post("/webhooks", json={"name": "rx", "url": SUBSCRIBER_URL}, headers=admin).json()
        receiver_secret.append(made["secret"])
        receiver.app.state.received.clear()  # type: ignore[attr-defined]
        receiver = TestClient(create_receiver(made["secret"]))
        transport.client = receiver
        ping = c.post(f"/webhooks/{made['id']}/test", headers=admin)
    assert ping.json() == {"status": "sent", "error": None, "http_status": 204}
    (got,) = receiver.get("/received").json()
    assert got["event"] == "ping" and set(got["payload"]) == {"id", "type", "created"}
    # a wrong secret on the receiver's side is a 401, which the sender treats as final
    bad = TestClient(create_receiver("whsec_wrong"))
    transport.client = bad
    with TestClient(create_app(session_factory, ingestion=ingestion, notifier=notifier)) as c:
        admin = login(c, org_a, org_a.manager)
        refused = c.post(f"/webhooks/{made['id']}/test", headers=admin).json()
    assert refused == {"status": "dead", "error": "http_401", "http_status": 401}
