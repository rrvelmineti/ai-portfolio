"""What HubSpot should show for one client, read from the database at the moment of the sync.

Counts, a stage, a time and a link, nothing else: no row, no value, no rule, no heading. The
stage follows the client's *latest* file, except that a client that has ever gone live stays
at the final stage (later files only update the counts, the time and the link)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from ai_platform_auth import TenantScope
from ai_platform_auth.models import Tenant
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from claims_onboarding.crm.config import CrmConfig
from claims_onboarding.models import (
    ClaimsFile,
    Client,
    ClientStatus,
    FileStatus,
    RuleResult,
    Severity,
)

PAGE = {
    FileStatus.RECEIVED: "intake", FileStatus.MASKED: "privacy", FileStatus.MAPPED: "mapping",
    FileStatus.UNDER_REVIEW: "mapping", FileStatus.RULES_RUN: "rules",
    FileStatus.ISSUES_SENT: "rules", FileStatus.READY_FOR_SIGNOFF: "signoff",
    FileStatus.LIVE: "signoff", FileStatus.ACCEPTED: "exceptions",
}  # fmt: skip


@dataclass(frozen=True)
class Snapshot:
    external_id: str  # the deal's unique id: "<tenant slug>:<client code>"
    client_code: str
    client_name: str
    has_deal: bool  # a client with no file yet is a company only
    stage: str | None  # a stage label from the config
    live_reached: bool
    row_count: int | None
    open_blockers: int
    last_event_at: datetime | None
    link: str | None


def build(session: Session, scope: TenantScope, client: Client, config: CrmConfig,
          base_url: str) -> Snapshot:  # fmt: skip
    tenant = session.get(Tenant, scope.tenant_id)
    slug = tenant.slug if tenant else ""
    external_id = f"{slug}:{client.code}"
    files = list(session.scalars(scope.apply(select(ClaimsFile), ClaimsFile)
                                 .where(ClaimsFile.client_id == client.id)
                                 .order_by(ClaimsFile.sequence)))  # fmt: skip
    if not files:
        return Snapshot(external_id, client.code, client.name, False, None, False, None, 0,
                        None, None)  # fmt: skip
    latest = files[-1]
    live = client.status == ClientStatus.LIVE or any(f.status == FileStatus.LIVE for f in files)
    stage = config.final_stage if live else config.stage_for(str(latest.status))
    blockers = session.scalar(select(func.count()).select_from(RuleResult).where(
        RuleResult.tenant_id == scope.tenant_id, RuleResult.file_id == latest.id,
        RuleResult.severity == Severity.BLOCKER, RuleResult.failed_rows > 0))  # fmt: skip
    page = PAGE.get(FileStatus(latest.status), "intake")
    return Snapshot(
        external_id=external_id, client_code=client.code, client_name=client.name,
        has_deal=True, stage=stage, live_reached=live, row_count=latest.row_count,
        open_blockers=int(blockers or 0), last_event_at=latest.status_changed_at,
        link=f"{base_url}/ui/{page}?file={latest.id}",
    )  # fmt: skip


def for_clients(session: Session, scope: TenantScope, client_ids: list[uuid.UUID] | None,
                config: CrmConfig, base_url: str) -> list[Snapshot]:  # fmt: skip
    """Snapshots of the given clients (or all of the tenant's), in code order."""
    stmt = scope.apply(select(Client), Client).order_by(Client.code)
    if client_ids is not None:
        stmt = stmt.where(Client.id.in_(client_ids))
    return [build(session, scope, c, config, base_url) for c in session.scalars(stmt)]
