"""Raw-file retention: encrypted raw files are deleted after ``CLAIMS_RAW_RETENTION_DAYS``
(default 30). Each deletion is audited (``claims.raw_file.deleted``) and recorded on the
file (``raw_deleted_at``). Parsed rows stay (encrypted): later phases work from them.

Runs as a scheduled owner job: ``python -m claims_onboarding.ingestion purge``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from ai_platform_auth import audit
from ai_platform_common.config import get_env
from sqlalchemy import select
from sqlalchemy.orm import Session

from claims_onboarding.ingestion.storage import ObjectStore
from claims_onboarding.models import ClaimsFile

DEFAULT_RETENTION_DAYS = 30


def retention_days(environ: Mapping[str, str] | None = None) -> int:
    raw = get_env("CLAIMS_RAW_RETENTION_DAYS", environ)
    days = int(raw) if raw else DEFAULT_RETENTION_DAYS
    if days < 1:
        raise ValueError("CLAIMS_RAW_RETENTION_DAYS must be at least 1")
    return days


def purge_expired_raw(
    session: Session, store: ObjectStore, *, days: int, now: datetime | None = None
) -> int:
    """Delete raw files older than ``days`` (all tenants). Returns how many. Caller commits."""
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=days)
    expired = session.scalars(
        select(ClaimsFile)
        .where(
            ClaimsFile.storage_key.is_not(None),
            ClaimsFile.raw_deleted_at.is_(None),
            ClaimsFile.created_at < cutoff,
        )
        .with_for_update(skip_locked=True)
    ).all()
    for file in expired:
        assert file.storage_key is not None  # noqa: S101 - filtered above
        store.delete(file.storage_key)
        file.raw_deleted_at = now
        audit(
            session,
            "claims.raw_file.deleted",
            tenant_id=file.tenant_id,
            user_id=None,
            resource_type="claims_file",
            resource_id=str(file.id),
            details={"age_days": (now - file.created_at).days, "retention_days": days},
        )
    session.flush()
    return len(expired)
