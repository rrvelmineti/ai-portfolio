"""Shared helpers for the issue-letter, comparison and notification tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from claims_onboarding import service
from claims_onboarding.ingestion import pipeline
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.ingestion.sources import IncomingFile
from claims_onboarding.models import ClaimsFile, FileStatus
from claims_onboarding.rules import service as rules
from claims_onboarding.synthetic.dictionary import HELDOUT_DIR, SYNTHETIC_DIR
from claims_onboarding.synthetic.formats import read
from claims_onboarding.synthetic.profiles import CLIENTS, HELDOUT_CLIENTS
from sqlalchemy.orm import Session

from .conftest import Org

PROFILES = {c.number: c for c in (*CLIENTS, *HELDOUT_CLIENTS)}


def week1_entries() -> list[tuple[Any, dict[str, Any]]]:
    """``(root, manifest entry)`` for week 1 of all 13 clients (10 development, 3 held out)."""
    out = []
    for root in (SYNTHETIC_DIR, HELDOUT_DIR):
        manifest = json.loads((root / "manifest.json").read_text("utf-8"))
        out += [(root, e) for e in manifest["files"] if e["week"] == 1]
    return sorted(out, key=lambda pair: pair[1]["client"])


def _key(root: Any, entry: dict[str, Any], kind: str) -> Any:  # noqa: ANN401
    return json.loads((root / entry[kind]["path"]).read_text("utf-8"))


def ingest_mapped(session: Session, org: Org, ing: Ingestion, root: Any, entry: dict[str, Any],  # noqa: ANN401
                  *, code: str, filename: str | None = None, data: bytes | None = None,
                  previous: ClaimsFile | None = None) -> ClaimsFile:  # fmt: skip
    """Ingest a synthetic file (or ``data``), set the client's formats (or reuse the
    client of ``previous``), approve the answer-key mappings and bring it to under_review."""
    profile = PROFILES[entry["client"]]
    if previous is None:
        client = service.create_client(session, org.scope, org.analyst, code=code, name="Plan")
        rules.set_formats(
            session,
            org.scope,
            org.analyst,
            client.id,
            date_format=profile.date_format,
            amount_style=profile.amount_style,
        )
        client_id = client.id
    else:
        client_id = previous.client_id
    payload = data if data is not None else (root / entry["path"]).read_bytes()
    name = filename or entry["path"].rsplit("/", 1)[1]
    incoming = IncomingFile(name, payload, "upload", org.analyst.id)
    file = pipeline.ingest(session, org.scope, org.analyst, client_id, incoming, ing,
                           previous_file_id=previous.id if previous else None).file  # fmt: skip
    assert file is not None
    file.created_at = datetime.fromisoformat(entry["as_of"]).replace(tzinfo=UTC)
    service.transition(session, org.scope, org.analyst, file.id, FileStatus.MASKED)
    service.transition(session, org.scope, org.analyst, file.id, FileStatus.MAPPED)
    targets = [c["target"] for c in _key(root, entry, "mapping_key")["columns"]]
    for column, target in zip(service.file_columns(session, org.scope, file.id), targets,
                              strict=True):  # fmt: skip
        m = service.suggest_mapping(session, org.scope, org.analyst, file.id,
                                    file_column_id=column.id, target_field=target)  # fmt: skip
        service.decide_mapping(session, org.scope, org.analyst2, m.id, approve=True)
    service.transition(session, org.scope, org.analyst, file.id, FileStatus.UNDER_REVIEW)
    return file


def at_rules_run(
    session: Session,
    org: Org,
    ing: Ingestion,
    root: Any,
    entry: dict[str, Any],  # noqa: ANN401
    *,
    code: str,
    **kw: Any,
) -> ClaimsFile:  # noqa: ANN401
    file = ingest_mapped(session, org, ing, root, entry, code=code, **kw)
    rules.run_rules(session, org.scope, org.analyst, file.id, ing.file_keys)
    assert file.status == FileStatus.RULES_RUN
    return file


def original_pii_values(root: Any, entry: dict[str, Any]) -> set[str]:  # noqa: ANN401
    """Every cell value in the file's personal-information columns (per its truth key):
    what must never appear in a letter."""
    profile = PROFILES[entry["client"]]
    headers, rows = read(profile.fmt, (root / entry["path"]).read_bytes())
    pii = {c["header"] for c in _key(root, entry, "pii_key")["columns"] if c["pii_type"] != "NONE"}
    wanted = [i for i, h in enumerate(headers) if h in pii]
    return {r[i].strip() for r in rows for i in wanted if i < len(r) and len(r[i].strip()) >= 4}
