"""The events and what an event may say.

A payload is built from an allow-list of fields: ids, the client's code, the status, and
counts. It never includes a row, a value, a rule's text or a column heading, so it is safe
to post to a chat channel or to a public repository.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from ai_platform_auth import TenantScope
from ai_platform_auth.models import Tenant
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from claims_onboarding import service
from claims_onboarding.models import (
    ClaimsFile,
    Destination,
    FileStatus,
    OutboxEvent,
    OutboxStatus,
    RuleResult,
    Severity,
    WebhookSubscription,
)
from claims_onboarding.notify.config import NotifyConfig

RECEIVED = "file.received"
ISSUES_SENT = "file.issues_sent"
READY_FOR_SIGNOFF = "file.ready_for_signoff"
LIVE = "file.live"
EXCEPTION = "file.exception"  # a recurring file needs a person (Phase 8): reason counts only
DIGEST = "recurring.digest"  # the daily counts of recurring files (Phase 8)
PING = "ping"  # a test delivery to one subscriber
EVENT_TYPES = (RECEIVED, ISSUES_SENT, READY_FOR_SIGNOFF, LIVE, EXCEPTION, DIGEST)
EVENT_FOR_STATUS = {
    FileStatus.ISSUES_SENT: ISSUES_SENT,
    FileStatus.READY_FOR_SIGNOFF: READY_FOR_SIGNOFF,
    FileStatus.LIVE: LIVE,
}
GITHUB_EVENTS = frozenset({ISSUES_SENT})
PAYLOAD_KEYS = frozenset({
    "id", "type", "created", "tenant", "client_code", "file_id", "file_sequence", "status",
    "rows", "failed_blockers", "failed_warnings", "failed_rows", "link",
    # Phase 8: reason kind -> count (fixed labels, never a heading or a value) and the digest counts
    "reasons", "period_hours", "auto_accepted", "accepted_by_manager", "exceptions",
    "reonboarding", "by_reason",
})  # fmt: skip
EXTRA_KEYS = frozenset({"reasons"})
PAGE = {RECEIVED: "intake", ISSUES_SENT: "rules", READY_FOR_SIGNOFF: "signoff", LIVE: "signoff",
        EXCEPTION: "exceptions"}  # fmt: skip


def build_payload(session: Session, scope: TenantScope, event_type: str, file: ClaimsFile,
                  config: NotifyConfig,
                  extra: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    client = service.get_client(session, scope, file.client_id)
    tenant = session.get(Tenant, scope.tenant_id)
    counts = dict(session.execute(
        select(RuleResult.severity, func.count()).where(
            RuleResult.tenant_id == scope.tenant_id, RuleResult.file_id == file.id,
            RuleResult.failed_rows > 0).group_by(RuleResult.severity)).all())  # fmt: skip
    failed_rows = session.scalar(select(func.coalesce(func.sum(RuleResult.failed_rows), 0)).where(
        RuleResult.tenant_id == scope.tenant_id, RuleResult.file_id == file.id))  # fmt: skip
    page = PAGE.get(event_type, "intake")
    payload = {
        "id": str(uuid.uuid4()),
        "type": event_type,
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "tenant": tenant.slug if tenant else "",
        "client_code": client.code,
        "file_id": str(file.id),
        "file_sequence": file.sequence,
        "status": str(file.status),
        "rows": file.row_count,
        "failed_blockers": int(counts.get(Severity.BLOCKER, 0)),
        "failed_warnings": int(counts.get(Severity.WARNING, 0)),
        "failed_rows": int(failed_rows or 0),
        "link": f"{config.base_url}/ui/{page}?file={file.id}",
    }
    payload.update({k: v for k, v in (extra or {}).items() if k in EXTRA_KEYS})
    return payload


def destinations(session: Session, scope: TenantScope, event_type: str,
                 config: NotifyConfig) -> list[tuple[str, uuid.UUID | None]]:  # fmt: skip
    """Every place this event goes: Slack and the GitHub workflow if configured, and each
    enabled subscriber that asked for it."""
    out: list[tuple[str, uuid.UUID | None]] = []
    if config.slack_enabled:
        out.append((Destination.SLACK, None))
    if config.github_enabled and event_type in GITHUB_EVENTS:
        out.append((Destination.GITHUB, None))
    for sub in session.scalars(scope.apply(select(WebhookSubscription), WebhookSubscription)
                               .where(WebhookSubscription.enabled.is_(True))):  # fmt: skip
        if event_type in sub.events:
            out.append((Destination.SIGNED, sub.id))
    return out


def emit_ping(session: Session, scope: TenantScope, sub: WebhookSubscription) -> uuid.UUID:
    """A test delivery to one subscriber: no file, no counts."""
    event_id = uuid.uuid4()
    row = OutboxEvent(
        id=uuid.uuid4(), tenant_id=scope.tenant_id, event_id=event_id, event_type=PING,
        destination=Destination.SIGNED, subscription_id=sub.id, status=OutboxStatus.PENDING,
        attempts=0, payload={"id": str(event_id), "type": PING,
                             "created": datetime.now(UTC).isoformat(timespec="seconds")},
    )  # fmt: skip
    session.add(row)
    session.flush()
    return row.id


def emit(session: Session, scope: TenantScope, event_type: str, file: ClaimsFile,
         config: NotifyConfig | None = None,
         extra: dict[str, Any] | None = None) -> list[uuid.UUID]:  # fmt: skip
    """Queue ``event_type`` for every destination, in the caller's transaction. The ids are
    remembered on the session so the notifier can deliver them once it commits."""
    config = config or NotifyConfig.from_env()
    where = destinations(session, scope, event_type, config)
    if not where:
        return []
    payload = build_payload(session, scope, event_type, file, config, extra)
    ids = []
    for destination, subscription_id in where:
        row = OutboxEvent(
            id=uuid.uuid4(), tenant_id=scope.tenant_id, event_id=uuid.UUID(payload["id"]),
            event_type=event_type, destination=destination, subscription_id=subscription_id,
            payload=payload, status=OutboxStatus.PENDING, attempts=0,
        )  # fmt: skip
        session.add(row)
        ids.append(row.id)
    session.flush()
    session.info.setdefault("notify_ids", []).extend(ids)
    return ids


def emit_digest(session: Session, scope: TenantScope, counts: dict[str, Any],
                config: NotifyConfig | None = None) -> list[uuid.UUID]:  # fmt: skip
    """Queue the daily digest: counts of recurring files and why some became exceptions.
    No client, no file, no heading, no value."""
    config = config or NotifyConfig.from_env()
    where = destinations(session, scope, DIGEST, config)
    if not where:
        return []
    tenant = session.get(Tenant, scope.tenant_id)
    event_id = uuid.uuid4()
    payload: dict[str, Any] = {
        "id": str(event_id), "type": DIGEST,
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "tenant": tenant.slug if tenant else "", "link": f"{config.base_url}/ui/exceptions",
        **{k: counts[k] for k in ("period_hours", "auto_accepted", "accepted_by_manager",
                                  "exceptions", "reonboarding", "by_reason") if k in counts},
    }  # fmt: skip
    ids = []
    for destination, subscription_id in where:
        row = OutboxEvent(
            id=uuid.uuid4(), tenant_id=scope.tenant_id, event_id=event_id, event_type=DIGEST,
            destination=destination, subscription_id=subscription_id, payload=payload,
            status=OutboxStatus.PENDING, attempts=0,
        )  # fmt: skip
        session.add(row)
        ids.append(row.id)
    session.flush()
    session.info.setdefault("notify_ids", []).extend(ids)
    return ids
