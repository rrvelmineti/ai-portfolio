"""Queue "sync this client" for HubSpot on the 7a outbox (default-deny: only when a token and
a tenant are configured, and only for that tenant)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from ai_platform_auth import TenantScope
from ai_platform_auth.models import Tenant
from sqlalchemy import select
from sqlalchemy.orm import Session

from claims_onboarding.models import Destination, OutboxEvent, OutboxStatus
from claims_onboarding.notify.config import NotifyConfig

SYNC = "crm.sync"


def allowed(session: Session, tenant_id: uuid.UUID, config: NotifyConfig) -> bool:
    """True only if HubSpot is configured and this is the one tenant it is configured for."""
    if not config.hubspot_enabled:
        return False
    tenant = session.get(Tenant, tenant_id)
    return tenant is not None and tenant.slug == config.hubspot_tenant


def emit_sync(session: Session, scope: TenantScope, client_id: uuid.UUID,
              config: NotifyConfig | None = None) -> uuid.UUID | None:  # fmt: skip
    """Queue one sync of ``client_id`` in the caller's transaction. Coalescing: a sync that is
    still waiting (``attempts == 0``, so delivery hasn't claimed it and hasn't read the client's
    state yet) already covers this change; one being delivered doesn't, so this queues another."""
    config = config or NotifyConfig.from_env()
    if not allowed(session, scope.tenant_id, config):
        return None
    waiting = session.scalar(select(OutboxEvent.id).where(
        OutboxEvent.tenant_id == scope.tenant_id, OutboxEvent.destination == Destination.HUBSPOT,
        OutboxEvent.status == OutboxStatus.PENDING, OutboxEvent.attempts == 0,
        OutboxEvent.payload["client_id"].astext == str(client_id)).limit(1))  # fmt: skip
    if waiting is not None:
        return None
    event_id = uuid.uuid4()
    row = OutboxEvent(
        id=uuid.uuid4(), tenant_id=scope.tenant_id, event_id=event_id, event_type=SYNC,
        destination=Destination.HUBSPOT, status=OutboxStatus.PENDING, attempts=0,
        payload={"id": str(event_id), "type": SYNC, "client_id": str(client_id),
                 "created": datetime.now(UTC).isoformat(timespec="seconds")},
    )  # fmt: skip
    session.add(row)
    session.flush()
    session.info.setdefault("notify_ids", []).append(row.id)
    return row.id
