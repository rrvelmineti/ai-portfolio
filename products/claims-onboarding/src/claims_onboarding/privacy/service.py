"""Masking files, privacy reports, corrections and the model context (ADR 0012).

``build_model_context`` is the **only** way to build model input from a claims file: the
headers plus a few masked rows. Masked rows hold surrogates and year-only dates, never
original values and never type labels; the column types stay in the privacy report.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from ai_platform_auth import Conflict, NotFound, TenantScope, User, audit
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from claims_onboarding import service
from claims_onboarding.ingestion.crypto import FileKeys, HashKeys
from claims_onboarding.models import ClaimsFile, Client, FileRow, FileStatus, PrivacyReport
from claims_onboarding.privacy.classify import ALL_TYPES, classify_columns
from claims_onboarding.privacy.mask import mask_table, privacy_report, surrogate_key

DEFAULT_SAMPLE_ROWS = 5
CORRECTABLE = frozenset({FileStatus.RECEIVED, FileStatus.MASKED})


def mask_rows(
    scope: TenantScope,
    file_id: uuid.UUID,
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    corrections: Mapping[str, str],
    hash_keys: HashKeys,
) -> tuple[list[list[str]], dict[str, Any]]:
    """Classify and mask one file's rows: ``(masked rows, privacy report)``. Pure."""
    hasher = hash_keys.current
    classes = classify_columns(headers, rows, corrections)
    as_of_year = datetime.now(UTC).year
    table = mask_table(rows, classes, surrogate_key(hasher.tenant_key(scope.tenant_id), file_id),
                       as_of_year=as_of_year)  # fmt: skip
    report = privacy_report(classes, table, rows=len(rows), hash_key_id=hasher.key_id,
                            as_of_year=as_of_year)  # fmt: skip
    return table.rows, report


def save_report(session: Session, scope: TenantScope, actor: User, file: ClaimsFile,
                report: dict[str, Any]) -> PrivacyReport:  # fmt: skip
    existing = session.scalar(scope.apply(select(PrivacyReport), PrivacyReport).where(
        PrivacyReport.file_id == file.id))  # fmt: skip
    if existing is None:
        existing = PrivacyReport(id=uuid.uuid4(), tenant_id=scope.tenant_id, file_id=file.id,
                                 report=report, created_by=actor.id)  # fmt: skip
        session.add(existing)
    else:
        existing.report = report
        existing.updated_at = datetime.now(UTC)
    session.flush()
    audit(session, "claims.privacy.masked", tenant_id=scope.tenant_id, user_id=actor.id,
          resource_type="claims_file", resource_id=str(file.id),
          details={"rows": report["rows"],
                   "masked_columns": sum(1 for c in report["columns"] if c["masked"]),
                   "masked_counts": report["masked_counts"]})  # fmt: skip
    return existing


def get_report(session: Session, scope: TenantScope, file_id: uuid.UUID) -> PrivacyReport:
    service.get_file(session, scope, file_id)  # 404 for other tenants
    report = session.scalar(scope.apply(select(PrivacyReport), PrivacyReport).where(
        PrivacyReport.file_id == file_id))  # fmt: skip
    if report is None:
        raise NotFound("this file has no privacy report yet")
    return report


def correct_classifications(
    session: Session,
    scope: TenantScope,
    actor: User,
    file_id: uuid.UUID,
    changes: Mapping[str, str],
    hash_keys: HashKeys,
    file_keys: FileKeys,
) -> PrivacyReport:
    """Save an analyst's column-type corrections for the client and re-mask the file."""
    file = service.get_file(session, scope, file_id)
    if file.status not in CORRECTABLE:
        raise Conflict(f"classifications can be corrected at received or masked (file is "
                       f"{file.status})")  # fmt: skip
    if file.wrapped_key is None:
        raise Conflict("this file was registered without its contents, so it can't be masked")
    bad = sorted(t for t in changes.values() if t not in ALL_TYPES)
    if bad:
        raise Conflict(f"unknown type(s) {bad}; use one of {sorted(ALL_TYPES)}")
    headers = [c.header for c in service.file_columns(session, scope, file.id)]
    if unknown := sorted(set(changes) - set(headers)):
        raise Conflict(f"not a column of this file: {unknown}")
    client = session.scalar(scope.apply(select(Client), Client).where(
        Client.id == file.client_id).with_for_update())  # fmt: skip
    assert client is not None  # noqa: S101 - the file's foreign key guarantees it
    merged = {**client.pii_overrides, **changes}
    data_key = file_keys.unwrap(file.wrapped_key)
    rows = session.scalars(scope.apply(select(FileRow), FileRow).where(
        FileRow.file_id == file.id).order_by(FileRow.row_number)).all()  # fmt: skip
    originals = [data_key.decrypt_row(r.data) for r in rows]
    masked, report = mask_rows(scope, file.id, headers, originals, merged, hash_keys)
    if rows:
        params = [{"id": r.id, "masked": m} for r, m in zip(rows, masked, strict=True)]
        session.execute(update(FileRow), params)
    client.pii_overrides = merged
    saved = save_report(session, scope, actor, file, report)
    audit(session, "claims.privacy.classification_corrected", tenant_id=scope.tenant_id,
          user_id=actor.id, resource_type="claims_client", resource_id=str(client.id),
          details={"file_id": str(file.id), "corrections": dict(changes)})  # fmt: skip
    return saved


def build_model_context(
    session: Session, scope: TenantScope, file_id: uuid.UUID, n: int = DEFAULT_SAMPLE_ROWS
) -> dict[str, Any]:
    """Headers plus ``n`` masked, non-blank rows: the only claims data a model may see.

    ``no_sample_columns`` lists the free-text columns whose sample values must never reach a
    model on the light profile (headings only, ADR 0024); empty on the full profile."""
    from claims_onboarding.privacy.mask import free_text_mode  # noqa: PLC0415

    file = service.get_file(session, scope, file_id)
    report = get_report(session, scope, file.id)  # refuses a file that hasn't been masked
    no_sample: list[int] = []
    if free_text_mode() == "mask":  # the light profile
        no_sample = [i for i, c in enumerate(report.report.get("columns", []))
                     if c.get("type") == "FREE_TEXT"]  # fmt: skip
    headers = [c.header for c in service.file_columns(session, scope, file.id)]
    masked = session.scalars(scope.apply(select(FileRow.masked), FileRow).where(
        FileRow.file_id == file.id, FileRow.blank.is_(False), FileRow.masked.is_not(None))
        .order_by(FileRow.row_number).limit(n)).all()  # fmt: skip
    return {"headers": headers, "sample_rows": [list(m) for m in masked if m is not None],
            "no_sample_columns": no_sample}  # fmt: skip
