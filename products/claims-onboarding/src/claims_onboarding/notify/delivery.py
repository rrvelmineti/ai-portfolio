"""Deliver outbox events (ADR 0017).

``Notifier.deliver`` takes pending events that are due, sends each to its destination, and
records the outcome. Within one call a failing event gets up to three quick attempts with a
short backoff; if it still fails it stays pending with a later ``next_attempt_at`` (exponential,
capped), and gives up as ``dead`` after ``MAX_ATTEMPTS``. A 4xx answer (other than 408/429) is
final: the receiver said no. Failures are logged as codes only (event id, destination, status
code) and never raise to the caller: delivery can't block the workflow.

Pending events are picked up again when the app starts and by
``python -m claims_onboarding.notify retry``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from ai_platform_auth import TenantScope
from sqlalchemy import event, select
from sqlalchemy.orm import Session, sessionmaker

from claims_onboarding.ingestion.crypto import FileKeys, KeyConfigError
from claims_onboarding.models import (
    Destination,
    OutboxEvent,
    OutboxStatus,
    WebhookSubscription,
)
from claims_onboarding.notify import sign
from claims_onboarding.notify.config import NotifyConfig
from claims_onboarding.notify.transport import HttpTransport, Requester, Transport, TransportError

log = logging.getLogger("claims_onboarding.notify")

QUICK_DELAYS = (1.0, 4.0)  # seconds slept between the quick attempts of one call
MAX_ATTEMPTS = 8  # in all, across calls, restarts and the retry command
RETRY_BASE_SECONDS = 300
RETRY_CAP_SECONDS = 6 * 3600
# While a worker is sending an event it holds a lease on it (next_attempt_at moves this far on):
# another worker, process or the retry command sees it as not due. If the worker dies mid-send the
# lease runs out and the event is tried again (at least once, never twice at the same time).
CLAIM_LEASE = timedelta(minutes=5)
FINAL_STATUSES = frozenset(range(400, 500)) - {408, 429}


def slack_message(payload: dict[str, Any]) -> dict[str, Any]:
    """Counts and a link; never row data."""
    if payload["type"] == "recurring.digest":
        by = ", ".join(f"{k} x{v}" for k, v in sorted(payload.get("by_reason", {}).items()))
        line = (
            f"Claims onboarding, last {payload.get('period_hours', 24)} hours: "
            f"{payload.get('auto_accepted', 0)} recurring files auto-accepted, "
            f"{payload.get('exceptions', 0)} exceptions"
            f"{f' ({by})' if by else ''}, {payload.get('reonboarding', 0)} re-onboarding"
        )
        return {"text": f"{line}. <{payload['link']}|Open>"}
    kind = str(payload["type"]).removeprefix("file.").replace("_", " ")
    line = (f"Claims onboarding: {payload['client_code']} file {payload['file_sequence']}: "
            f"{kind}")  # fmt: skip
    if payload.get("reasons"):
        why = ", ".join(f"{k} x{v}" for k, v in sorted(payload["reasons"].items()))
        line += f" ({why})"
    if payload["failed_blockers"] or payload["failed_warnings"]:
        line += (f" ({payload['failed_blockers']} blocking and {payload['failed_warnings']} "
                 f"warning rules failed on {payload['failed_rows']} rows)")  # fmt: skip
    return {"text": f"{line}. <{payload['link']}|Open>"}


def github_inputs(payload: dict[str, Any]) -> dict[str, str]:
    """The only things a public repository sees: client code, file id, counts, the link
    (workflow_dispatch inputs are strings)."""
    return {
        "client_code": str(payload["client_code"]),
        "file_id": str(payload["file_id"]),
        "failed_blockers": str(payload["failed_blockers"]),
        "failed_warnings": str(payload["failed_warnings"]),
        "failed_rows": str(payload["failed_rows"]),
        "link": str(payload["link"]),
    }


class Notifier:
    def __init__(
        self,
        factory: sessionmaker[Session],
        *,
        file_keys: FileKeys | None = None,
        config: NotifyConfig | None = None,
        transport: Transport | None = None,
        sleep: Callable[[float], Any] = time.sleep,
        spawn: Callable[[Callable[[], None]], Any] | None = None,
        crm_requester: Requester | None = None,
    ) -> None:
        self.factory = factory
        self.file_keys = file_keys
        self._config = config
        self.transport: Transport = transport or HttpTransport()
        self.sleep = sleep
        self._spawn = spawn if spawn is not None else self._thread
        self.crm_requester: Requester = crm_requester or HttpTransport()
        self._syncer: Any = None  # the HubSpot syncer (keeps the stage ids between deliveries)
        self._syncer_key: str | None = None

    @property
    def config(self) -> NotifyConfig:
        return self._config or NotifyConfig.from_env()

    # -- triggering ----------------------------------------------------------------

    @staticmethod
    def _thread(fn: Callable[[], None]) -> None:
        threading.Thread(target=fn, daemon=True, name="claims-notify").start()

    def install(self) -> None:
        """Deliver an event as soon as the transaction that wrote it commits."""

        def after_commit(session: Session) -> None:
            ids = session.info.pop("notify_ids", [])
            if ids:
                self.kick(ids)

        def discard(session: Session) -> None:
            session.info.pop("notify_ids", None)

        event.listen(self.factory, "after_commit", after_commit)
        event.listen(self.factory, "after_rollback", discard)

    def kick(self, ids: Sequence[uuid.UUID]) -> None:
        self._spawn(lambda: self._run(ids))

    def start(self) -> None:
        """App startup: resend whatever is still pending (never blocks, never raises)."""
        self._spawn(self._run)

    # -- delivery -------------------------------------------------------------------

    def _run(self, ids: Sequence[uuid.UUID] | None = None) -> None:
        self.deliver(ids)

    def deliver(self, ids: Sequence[uuid.UUID] | None = None) -> dict[str, int]:
        """Send due pending events (just ``ids`` if given). Returns counts by outcome."""
        counts = {"sent": 0, "retry": 0, "dead": 0}
        try:
            with self.factory() as session:
                stmt = select(OutboxEvent.id).where(
                    OutboxEvent.status == OutboxStatus.PENDING,
                    OutboxEvent.next_attempt_at <= datetime.now(UTC),
                ).order_by(OutboxEvent.created_at)  # fmt: skip
                if ids is not None:
                    stmt = stmt.where(OutboxEvent.id.in_(list(ids)))
                due = list(session.scalars(stmt))
            for row_id in due:
                outcome = self._deliver_one(row_id)
                if outcome in counts:  # "skip": another worker holds the lease on this event
                    counts[outcome] += 1
        except Exception:  # noqa: BLE001 - delivery must never break its caller
            log.exception("notification delivery failed")  # type + traceback, no payload
        return counts

    def _deliver_one(self, row_id: uuid.UUID) -> str:
        with self.factory() as session:
            # Lock the row so two workers cannot both take it (SKIP LOCKED: the loser moves on),
            # and take the lease below inside the same transaction.
            row = session.scalar(select(OutboxEvent).where(OutboxEvent.id == row_id)
                                 .with_for_update(skip_locked=True))  # fmt: skip
            if row is None:
                return "skip"  # locked by another worker right now
            if row.status != OutboxStatus.PENDING:
                return "sent"
            if row.next_attempt_at > datetime.now(UTC):
                return "skip"  # another worker holds the lease (or it is not due yet)
            code: str | None = None
            http_status: int | None = None
            # Claim the row before sending: count this attempt and commit. A HubSpot sync reads
            # the client's state when it runs, so a change that comes in after that must queue
            # a new sync, and ``crm.events.emit_sync`` only joins rows nobody has picked up.
            row.attempts += 1
            row.next_attempt_at = datetime.now(UTC) + CLAIM_LEASE
            session.commit()
            for n in range(len(QUICK_DELAYS) + 1):
                if n > 0:
                    row.attempts += 1
                code, http_status = self._attempt(session, row)
                if code is None or (http_status in FINAL_STATUSES) or code in _FINAL_CODES:
                    break
                if n < len(QUICK_DELAYS):
                    self.sleep(QUICK_DELAYS[n])
            row.last_status = http_status
            row.last_error = code
            now = datetime.now(UTC)
            if code is None:
                row.status, row.sent_at, outcome = OutboxStatus.SENT, now, "sent"
            elif http_status in FINAL_STATUSES or code in _FINAL_CODES or (
                    row.attempts >= MAX_ATTEMPTS):  # fmt: skip
                row.status, outcome = OutboxStatus.DEAD, "dead"
            else:
                delay = min(RETRY_BASE_SECONDS * 2 ** max(0, row.attempts - 4), RETRY_CAP_SECONDS)
                row.next_attempt_at = now + timedelta(seconds=delay)
                outcome = "retry"
            session.commit()
            log.info("notification %s", outcome, extra={
                "outbox_id": str(row.id), "destination": row.destination,
                "event": row.event_type, "error": code, "http_status": http_status})  # fmt: skip
            return outcome

    def _attempt(self, session: Session, row: OutboxEvent) -> tuple[str | None, int | None]:
        """One try. ``(None, status)`` on success, else ``(code, status or None)``."""
        if row.destination == Destination.HUBSPOT:
            return self._attempt_hubspot(session, row)
        try:
            url, body, headers, guard, proxy = self._request(session, row)
            status = self.transport.post(url, body, headers, guard=guard, proxy=proxy)
        except TransportError as exc:
            return exc.code, None
        except _Unsendable as exc:
            return exc.code, None
        if 200 <= status < 300:
            return None, status
        if 300 <= status < 400:
            return "redirect", status  # never followed
        return f"http_{status}", status

    def _attempt_hubspot(self, session: Session, row: OutboxEvent) -> tuple[str | None, int | None]:
        """Sync one client to HubSpot from the database's *current* state (so a retried or
        out-of-order delivery can't push an old stage). Default-deny: only for the one tenant
        named in ``HUBSPOT_TENANT``, checked again here."""
        from claims_onboarding.crm import config as crm_config  # noqa: PLC0415 - optional part
        from claims_onboarding.crm import snapshot
        from claims_onboarding.crm.events import allowed
        from claims_onboarding.crm.hubspot import HubSpotClient, HubSpotError
        from claims_onboarding.crm.sync import Syncer

        cfg = self.config
        if cfg.hubspot_token is None or not allowed(session, row.tenant_id, cfg):
            return "not_configured", None
        try:
            mapping = crm_config.load()
            key = hashlib.sha256(cfg.hubspot_token.encode()).hexdigest()  # (not the token)
            if self._syncer is None or self._syncer_key != key:
                hub = HubSpotClient(cfg.hubspot_token, self.crm_requester, sleep=self.sleep)
                self._syncer, self._syncer_key = Syncer(hub, mapping), key
            scope = TenantScope(row.tenant_id)
            snaps = snapshot.for_clients(session, scope, [uuid.UUID(row.payload["client_id"])],
                                         mapping, cfg.base_url)  # fmt: skip
            self._syncer.sync(snaps)
        except crm_config.CrmConfigError:
            return "not_configured", None
        except HubSpotError as exc:
            if exc.code == "setup_needed":
                self._syncer = None  # look the stages up again next time
            return exc.code, exc.status
        return None, 200

    def _request(self, session: Session, row: OutboxEvent
                 ) -> tuple[str, bytes, dict[str, str], bool, bool]:  # fmt: skip
        cfg = self.config
        payload = row.payload
        json_headers = {"Content-Type": "application/json", "User-Agent": "claims-onboarding"}
        if row.destination == Destination.SLACK:
            if not cfg.slack_enabled or cfg.slack_url is None:
                raise _Unsendable("not_configured")
            body = json.dumps(slack_message(payload)).encode()
            return cfg.slack_url, body, json_headers, False, True
        if row.destination == Destination.GITHUB:
            if not cfg.github_enabled or cfg.github_token is None:
                raise _Unsendable("not_configured")
            url = (f"https://api.github.com/repos/{cfg.github_repo}/actions/workflows/"
                   f"{cfg.github_workflow}/dispatches")  # fmt: skip
            body = json.dumps({"ref": cfg.github_ref, "inputs": github_inputs(payload)}).encode()
            headers = {**json_headers, "Accept": "application/vnd.github+json",
                       "Authorization": f"Bearer {cfg.github_token}",
                       "X-GitHub-Api-Version": "2022-11-28"}  # fmt: skip
            return url, body, headers, False, True
        # a subscriber: its URL and secret are sealed in the subscription
        sub = session.get(WebhookSubscription, row.subscription_id) if row.subscription_id else None
        if sub is None or not sub.enabled:
            raise _Unsendable("subscription_gone")
        if self.file_keys is None:
            raise _Unsendable("not_configured")
        try:
            creds = self.file_keys.unseal(bytes(sub.credentials_enc))
        except KeyConfigError:
            raise _Unsendable("credentials_unreadable") from None
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
        headers = {**json_headers, "X-Claims-Event": row.event_type,
                   "X-Claims-Delivery": str(row.id),
                   sign.HEADER: sign.sign(creds["secret"], body)}  # fmt: skip
        return creds["url"], body, headers, True, False


class _Unsendable(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# a permanent condition: trying again won't change it
_FINAL_CODES = frozenset({"not_configured", "subscription_gone", "credentials_unreadable",
                          "bad_url", "host_refused", "redirect", "unauthorized", "forbidden",
                          "invalid_request", "setup_needed"})  # fmt: skip
