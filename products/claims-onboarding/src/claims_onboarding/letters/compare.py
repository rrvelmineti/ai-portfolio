"""Resubmission comparison (Phase 7a; ADR 0017): a corrected file against the one it
replaces. Matching is by rule (``rule_key``, stable across versions) and the client's own
column heading, not by row, because rows renumber between files. Counts and headings only.

- **fixed**: failed before, doesn't now;
- **still open**: fails in both (with the row counts);
- **new**: fails now and never failed in this client's earlier files;
- **regressed**: fails now, failed in an earlier file, but passed in the one just before.
"""

from __future__ import annotations

import uuid
from typing import Any

from ai_platform_auth import TenantScope
from sqlalchemy import select
from sqlalchemy.orm import Session

from claims_onboarding import service
from claims_onboarding.letters import build
from claims_onboarding.models import ClaimsFile, FileComparison


def _headers(session: Session, scope: TenantScope, file_id: uuid.UUID) -> list[str]:
    return [c.header for c in service.file_columns(session, scope, file_id)]


def _ancestors(session: Session, scope: TenantScope, file: ClaimsFile) -> list[ClaimsFile]:
    """The files this one replaced, nearest first."""
    out: list[ClaimsFile] = []
    seen = {file.id}
    cursor = file.previous_file_id
    while cursor is not None and cursor not in seen:
        prev = service.get_file(session, scope, cursor)
        out.append(prev)
        seen.add(prev.id)
        cursor = prev.previous_file_id
    return out


def compute(session: Session, scope: TenantScope, file_id: uuid.UUID) -> dict[str, Any] | None:
    """Compare ``file_id`` with its predecessor from the stored rule results, and store the
    result (replacing an earlier one if the rules ran again). ``None`` for a first file."""
    file = service.get_file(session, scope, file_id)
    chain = _ancestors(session, scope, file)
    if not chain:
        return None
    prev = chain[0]
    now = {i["key"]: i for i in build.facts(session, scope, file.id)}
    before = {i["key"]: i for i in build.facts(session, scope, prev.id)}
    ever = {i["key"] for a in chain for i in build.facts(session, scope, a.id)}

    def entry(item: dict[str, Any], **extra: Any) -> dict[str, Any]:  # noqa: ANN401
        return {"key": item["key"], "rule": item["rule"], "column": item["column"],
                "severity": item["severity"], **extra}  # fmt: skip

    fixed = [entry(before[k], previous_rows=before[k]["failed_rows"])
             for k in sorted(before) if k not in now]  # fmt: skip
    still = [entry(now[k], previous_rows=before[k]["failed_rows"], rows=now[k]["failed_rows"],
                   change=now[k]["failed_rows"] - before[k]["failed_rows"])
             for k in sorted(now) if k in before]  # fmt: skip
    new = [entry(now[k], rows=now[k]["failed_rows"]) for k in sorted(now)
           if k not in before and k not in ever]  # fmt: skip
    regressed = [entry(now[k], rows=now[k]["failed_rows"]) for k in sorted(now)
                 if k not in before and k in ever]  # fmt: skip

    old_cols, new_cols = _headers(session, scope, prev.id), _headers(session, scope, file.id)
    old_map = {h: t for t, h in build.header_by_target(session, scope, prev.id).items()}
    new_map = {h: t for t, h in build.header_by_target(session, scope, file.id).items()}
    remapped = [
        {"column": h, "from": old_map[h], "to": new_map[h]}
        for h in new_cols
        if h in old_map and h in new_map and old_map[h] != new_map[h]
    ]
    result: dict[str, Any] = {
        "file_id": str(file.id), "previous_file_id": str(prev.id),
        "sequence": file.sequence, "previous_sequence": prev.sequence,
        "rows": {"previous": prev.row_count, "now": file.row_count,
                 "change": (file.row_count or 0) - (prev.row_count or 0)},
        "columns": {"added": [h for h in new_cols if h not in old_cols],
                    "removed": [h for h in old_cols if h not in new_cols],
                    "remapped": remapped},
        "fixed": fixed, "still_open": still, "new": new, "regressed": regressed,
        "summary": {"fixed": len(fixed), "still_open": len(still), "new": len(new),
                    "regressed": len(regressed)},
    }  # fmt: skip
    row = session.scalar(scope.apply(select(FileComparison), FileComparison)
                         .where(FileComparison.file_id == file.id))  # fmt: skip
    if row is None:
        session.add(FileComparison(id=uuid.uuid4(), tenant_id=scope.tenant_id, file_id=file.id,
                                   previous_file_id=prev.id, result=result))  # fmt: skip
    else:
        row.result = result
    session.flush()
    return result


def get(session: Session, scope: TenantScope, file_id: uuid.UUID) -> dict[str, Any] | None:
    service.get_file(session, scope, file_id)
    row = session.scalar(scope.apply(select(FileComparison), FileComparison)
                         .where(FileComparison.file_id == file_id))  # fmt: skip
    return None if row is None else dict(row.result)


__all__ = ["compute", "get"]
