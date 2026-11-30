"""The ingestion pipeline: one incoming file -> an intake report, and either a ``received``
file with encrypted rows or a rejection.

Order, so nothing unsafe is parsed and nothing rejected is kept:

1. safety checks on the raw bytes (``safety.py``), and exact-duplicate detection (same
   SHA-256 for the same client);
2. parsing with the client's saved overrides (``parse.py``);
3. on any problem: an ``intakes`` row with the reasons (audited ``claims.intake.rejected``);
   the raw bytes are dropped, never stored, and no ``files`` row exists;
4. on success: the raw file is encrypted with a fresh data key and stored; the file is
   registered at ``received`` with its headers; every row is stored encrypted, with a
   per-tenant HMAC; near-duplicates (same rows, different file) are flagged; the report
   is saved (audited ``claims.intake.accepted``).

Raw values never reach Postgres in clear text, the report or a log line: reports carry
counts, row/line numbers and column names only.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from ai_platform_auth import Conflict, NotFound, TenantScope, User, audit
from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from claims_onboarding import service
from claims_onboarding.ingestion.crypto import DataKey, FileKeys, HashKeys
from claims_onboarding.ingestion.parse import (
    Overrides,
    Parsed,
    ParseFailed,
    formula_cells,
    parse,
)
from claims_onboarding.ingestion.safety import Limits, check
from claims_onboarding.ingestion.sources import IncomingFile
from claims_onboarding.ingestion.storage import ObjectStore, store_from_env
from claims_onboarding.models import (
    ClaimsFile,
    Client,
    ColumnMapping,
    FileColumn,
    FileRow,
    FileStatus,
    Intake,
    IntakeStatus,
)
from claims_onboarding.privacy import service as privacy


@dataclass(frozen=True)
class Ingestion:
    """What ingestion needs: where raw files go, the keys, and the limits."""

    store: ObjectStore
    file_keys: FileKeys
    hash_keys: HashKeys
    limits: Limits = field(default_factory=Limits)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Ingestion:
        return cls(
            store_from_env(environ),
            FileKeys.from_env(environ),
            HashKeys.from_env(environ),
            Limits.from_env(environ),
        )


@dataclass
class IntakeResult:
    intake: Intake
    file: ClaimsFile | None

    @property
    def accepted(self) -> bool:
        return self.file is not None


def _audit(
    session: Session,
    scope: TenantScope,
    actor_id: uuid.UUID | None,
    action: str,
    resource_type: str,
    resource_id: uuid.UUID,
    **details: object,
) -> None:
    audit(
        session,
        action,
        tenant_id=scope.tenant_id,
        user_id=actor_id,
        resource_type=resource_type,
        resource_id=str(resource_id),
        details={
            k: (str(v) if isinstance(v, uuid.UUID) else v)
            for k, v in details.items()
            if v is not None
        },
    )


def ingest(
    session: Session,
    scope: TenantScope,
    actor: User,
    client_id: uuid.UUID,
    incoming: IncomingFile,
    ing: Ingestion,
    *,
    previous_file_id: uuid.UUID | None = None,
    auto_advance: bool = False,
) -> IntakeResult:
    """Run one file through intake. The caller commits (rejections are committed too).

    ``auto_advance``: an accepted file moves ``received -> masked`` by itself (the privacy report
    exists), audited as the system workflow user. The upload and the watch folder ask for it;
    the seed and the evaluations that script every step themselves don't."""
    client = service.get_client(session, scope, client_id)
    data = incoming.data
    sha = hashlib.sha256(data).hexdigest()
    safety = check(incoming.filename, data, ing.limits)
    reasons = list(safety.reasons)
    duplicate = session.scalar(
        scope.apply(select(ClaimsFile), ClaimsFile).where(
            ClaimsFile.client_id == client.id, ClaimsFile.sha256 == sha
        )
    )
    if duplicate is not None:
        reasons.append(
            f"duplicate: this exact file was already received as {duplicate.filename!r} "
            f"(file {duplicate.id})"
        )
    overrides = Overrides.from_json(client.parse_overrides)
    parsed: Parsed | None = None
    if not reasons and safety.kind:
        try:
            parsed = parse(data, safety.kind, overrides, ing.limits)
        except ParseFailed as exc:
            reasons.extend(exc.problems)
        except Exception as exc:  # noqa: BLE001 - any parser failure is a rejection, not a 500
            reasons.append(f"the file couldn't be read ({type(exc).__name__})")

    intake = Intake(
        id=uuid.uuid4(),
        tenant_id=scope.tenant_id,
        client_id=client.id,
        source=incoming.source,
        filename=safety.filename,
        size_bytes=len(data),
        sha256=sha,
        kind=safety.kind,
        received_by=incoming.received_by,
        status=IntakeStatus.REJECTED if reasons else IntakeStatus.ACCEPTED,
        reasons=reasons,
        report={},
    )
    session.add(intake)
    session.flush()
    if reasons or parsed is None:
        intake.report = {
            "status": "rejected",
            "filename": safety.filename,
            "size_bytes": len(data),
            "sniffed": safety.kind,
            "rejected_reasons": reasons,
        }
        session.flush()
        _audit(
            session,
            scope,
            actor.id,
            "claims.intake.rejected",
            "claims_intake",
            intake.id,
            client_id=client.id,
            source=incoming.source,
            reasons=len(reasons),
            duplicate_of=duplicate.id if duplicate else None,
        )
        return IntakeResult(intake, None)

    data_key, wrapped = ing.file_keys.new_data_key()
    storage_key = f"{scope.tenant_id}/{uuid.uuid4()}.bin"
    ing.store.put(storage_key, data_key.encrypt(data))
    try:
        file = service.register_file(
            session,
            scope,
            actor,
            client.id,
            filename=safety.filename,
            sha256=sha,
            size_bytes=len(data),
            headers=parsed.headers,
            row_count=len(parsed.rows),
            previous_file_id=previous_file_id,
        )
        file.intake_id, file.storage_key, file.wrapped_key = intake.id, storage_key, wrapped
        masked, privacy_report = privacy.mask_rows(
            scope, file.id, parsed.headers, parsed.rows, client.pii_overrides, ing.hash_keys
        )
        report = _store_rows(session, scope, file, parsed, data_key, ing.hash_keys, masked)
        privacy.save_report(session, scope, actor, file, privacy_report)
        report.update(
            {
                "status": "accepted",
                "filename": safety.filename,
                "size_bytes": len(data),
                "overrides_applied": overrides.to_json(),
            }
        )
        intake.report = report
        session.flush()
    except BaseException:
        ing.store.delete(storage_key)  # never leave an orphaned raw file behind
        raise
    _audit(
        session,
        scope,
        actor.id,
        "claims.intake.accepted",
        "claims_intake",
        intake.id,
        client_id=client.id,
        file_id=file.id,
        source=incoming.source,
        rows=len(parsed.rows),
        near_duplicate_of=report.get("near_duplicate_of"),
    )
    from claims_onboarding.recurring import service as recurring  # noqa: PLC0415 - import cycle

    recurring.on_ingested(session, scope, file, ing)  # a no-op unless the client has a version
    if auto_advance:
        service.auto_mask(session, scope, file)  # a recurring file was masked by the line above
    return IntakeResult(intake, file)


def _store_rows(
    session: Session,
    scope: TenantScope,
    file: ClaimsFile,
    parsed: Parsed,
    data_key: DataKey,
    hash_keys: HashKeys,
    masked: Sequence[Sequence[str]],
) -> dict[str, Any]:
    """Encrypt and insert every row with its masked copy; return the report (no values,
    positions only)."""
    hasher = hash_keys.current
    hashes = [hasher.row(scope.tenant_id, cells) for cells in parsed.rows]
    first_seen: dict[str, int] = {}
    duplicates: list[dict[str, int]] = []
    blank = set(parsed.blank_rows)
    records = []
    rows = zip(parsed.rows, parsed.lines, hashes, masked, strict=True)
    for n, (cells, line, h, masked_cells) in enumerate(rows, 1):
        duplicate_of = first_seen.get(h) if n not in blank else None
        if duplicate_of is not None:
            duplicates.append({"row": n, "line": line, "duplicate_of": duplicate_of})
        elif n not in blank:
            first_seen[h] = n
        records.append(
            {
                "id": uuid.uuid4(),
                "tenant_id": scope.tenant_id,
                "file_id": file.id,
                "row_number": n,
                "line": line,
                "data": data_key.encrypt_row(cells),
                "masked": list(masked_cells),
                "row_hash": h,
                "hash_key": hasher.key_id,
                "blank": n in blank,
                "duplicate_of": duplicate_of,
            }
        )
    if records:
        session.execute(insert(FileRow), records)
    file.rows_hash = hasher.rows(scope.tenant_id, hashes)
    file.rows_hash_key = hasher.key_id
    near = _near_duplicate(session, scope, file, hashes, hash_keys)
    return {
        "detected": parsed.detected(),
        "headers": parsed.headers,
        "row_count": len(parsed.rows),
        "footer": _footer_totals(parsed),
        "blank_rows": parsed.blank_rows,
        "duplicate_rows": duplicates,
        "formula_cells": formula_cells(parsed),
        "near_duplicate_of": str(near.id) if near else None,
        "near_duplicate_filename": near.filename if near else None,
    }


def _near_duplicate(
    session: Session,
    scope: TenantScope,
    file: ClaimsFile,
    hashes: Sequence[str],
    hash_keys: HashKeys,
) -> ClaimsFile | None:
    """An earlier file of this client with the same rows, under any configured hash key."""
    for hasher in hash_keys.all():
        rows_hash = (
            hasher.rows(scope.tenant_id, hashes)
            if hasher.key_id != file.rows_hash_key
            else file.rows_hash
        )
        match = session.scalar(
            scope.apply(select(ClaimsFile), ClaimsFile)
            .where(
                ClaimsFile.client_id == file.client_id,
                ClaimsFile.id != file.id,
                ClaimsFile.rows_hash_key == hasher.key_id,
                ClaimsFile.rows_hash == rows_hash,
            )
            .order_by(ClaimsFile.created_at)
            .limit(1)
        )
        if match is not None:
            return match
    return None


def _amount(value: str) -> Decimal | None:
    try:
        return Decimal(value.strip().replace("$", "").replace(",", ""))
    except InvalidOperation:
        return None


def _footer_totals(parsed: Parsed) -> dict[str, Any] | None:
    """Footer cells that hold a number vs the same column summed over the rows."""
    if parsed.footer is None:
        return None
    totals = []
    for i, cell in enumerate(parsed.footer[1:], start=1):
        declared = _amount(cell) if cell.strip() else None
        if declared is None or i >= len(parsed.headers):
            continue
        values = [_amount(r[i]) for r in parsed.rows]
        computed = sum((v for v in values if v is not None), Decimal(0))
        totals.append(
            {
                "column": parsed.headers[i],
                "footer": str(declared),
                "computed": str(computed),
                "matches": declared == computed,
            }
        )
    return {"label": parsed.footer[0].strip(), "row_count": len(parsed.rows), "totals": totals}


# ---------------------------------------------------------------- re-parse with overrides


def reparse(
    session: Session,
    scope: TenantScope,
    actor: User,
    file_id: uuid.UUID,
    changes: Mapping[str, Any],
    ing: Ingestion,
) -> Intake:
    """Parse a ``received`` file again with overrides; save them on the client for its next
    files. Its columns and rows are replaced (nothing references them yet at ``received``)."""
    file = service.get_file(session, scope, file_id)
    if file.status not in (FileStatus.RECEIVED, FileStatus.MASKED):
        raise Conflict(
            f"only a file at received or masked can be re-parsed (this one is {file.status})"
        )
    if file.status == FileStatus.MASKED and session.scalar(
            scope.apply(select(func.count()).select_from(ColumnMapping), ColumnMapping)
            .where(ColumnMapping.file_id == file.id)):  # fmt: skip
        raise Conflict(
            "this file already has mappings, so it can't be re-parsed: its columns "
            "would change under them"
        )
    if file.storage_key is None or file.wrapped_key is None or file.intake_id is None:
        raise Conflict("this file was registered without its contents, so it can't be re-parsed")
    if file.raw_deleted_at is not None:
        raise Conflict("this file's raw contents were deleted by the retention policy")
    client = session.scalar(
        scope.apply(select(Client), Client).where(Client.id == file.client_id).with_for_update()
    )
    intake = session.scalar(scope.apply(select(Intake), Intake).where(Intake.id == file.intake_id))
    if client is None or intake is None:  # pragma: no cover - foreign keys guarantee both
        raise NotFound("file not found")
    try:
        merged = Overrides.from_json({**client.parse_overrides, **changes})
    except (TypeError, ValueError) as exc:
        raise Conflict(f"invalid override: {exc}") from None
    data_key = ing.file_keys.unwrap(file.wrapped_key)
    data = data_key.decrypt(ing.store.get(file.storage_key))
    kind = intake.kind or "text"
    try:
        parsed = parse(data, kind, merged, ing.limits)
    except ParseFailed as exc:
        raise Conflict(
            "the file can't be parsed with these settings: " + "; ".join(exc.problems)
        ) from None
    # the database's delete guard (migration 0003) checks this tenant setting and the
    # file's status; SET LOCAL, so it ends with the transaction
    session.execute(select(func.set_config("claims.tenant_id", str(scope.tenant_id), True)))
    session.execute(
        delete(FileRow).where(FileRow.tenant_id == scope.tenant_id, FileRow.file_id == file.id)
    )
    session.execute(
        delete(FileColumn).where(
            FileColumn.tenant_id == scope.tenant_id, FileColumn.file_id == file.id
        )
    )
    session.add_all(
        FileColumn(
            id=uuid.uuid4(), tenant_id=scope.tenant_id, file_id=file.id, position=i, header=h
        )
        for i, h in enumerate(parsed.headers)
    )
    file.row_count = len(parsed.rows)
    masked, privacy_report = privacy.mask_rows(
        scope, file.id, parsed.headers, parsed.rows, client.pii_overrides, ing.hash_keys
    )
    report = _store_rows(session, scope, file, parsed, data_key, ing.hash_keys, masked)
    privacy.save_report(session, scope, actor, file, privacy_report)
    report.update(
        {
            "status": "accepted",
            "filename": file.filename,
            "size_bytes": file.size_bytes,
            "overrides_applied": merged.to_json(),
        }
    )
    intake.report = report
    client.parse_overrides = merged.to_json()
    session.flush()
    _audit(
        session,
        scope,
        actor.id,
        "claims.file.reparsed",
        "claims_file",
        file.id,
        overrides=merged.to_json(),
        rows=len(parsed.rows),
    )
    _audit(
        session,
        scope,
        actor.id,
        "claims.client.parse_overrides_saved",
        "claims_client",
        client.id,
        overrides=merged.to_json(),
    )
    return intake


def intake_for(session: Session, scope: TenantScope, intake_id: uuid.UUID) -> Intake:
    intake = session.scalar(scope.apply(select(Intake), Intake).where(Intake.id == intake_id))
    if intake is None:
        raise NotFound("intake not found")
    return intake


def file_id_for_intake(
    session: Session, scope: TenantScope, intake_id: uuid.UUID
) -> uuid.UUID | None:
    return session.scalar(
        scope.apply(select(ClaimsFile.id), ClaimsFile).where(ClaimsFile.intake_id == intake_id)
    )
