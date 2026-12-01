"""Mapping in the app: run the pipeline on a file, store the suggestions, take decisions,
and learn from approvals (ADR 0013). Tenant-scoped and audited, like ``service.py``.

- ``run``: only for a ``masked`` file. Its input is ``build_model_context`` (headers plus
  masked samples). Each confident column becomes a ``suggested`` mapping (with confidence,
  model, reason and sources); abstained, ambiguous and withheld columns are kept in the
  run, with their candidates, for the analyst. The file moves to ``mapped``.
- ``decide``: approve, reject or edit (choose another target, or one for a column the
  pipeline didn't suggest), one column or many at once. The analyst always decides.
- An **approved** mapping becomes a retrieval example (readable header plus sample shape,
  no values -> target) for the tenant's next files; withdrawing the approval removes it.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from decimal import Decimal
from typing import Any, Literal

from ai_platform_auth import Conflict, NotFound, TenantScope, User, audit
from ai_platform_gateway import CallRefused, GatewayError
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from claims_onboarding import service
from claims_onboarding.mapping import llm as llm_module
from claims_onboarding.mapping.embed import Embedder, GatewayEmbedder, get_embedder
from claims_onboarding.mapping.pipeline import ALL_SIGNALS, PipelineResult
from claims_onboarding.mapping.pipeline import run as run_pipeline
from claims_onboarding.mapping.retrieval import UNMAPPED, Example, Hit, field_examples
from claims_onboarding.models import (
    ClaimsFile,
    ColumnMapping,
    FileStatus,
    MappingExample,
    MappingRun,
    MappingStatus,
)
from claims_onboarding.privacy.service import build_model_context
from claims_onboarding.synthetic.dictionary import Dictionary, load_dictionary

_FIELD_CACHE: dict[tuple[str, int], list[Example]] = {}


class PgIndex:
    """Dictionary fields in memory; this tenant's approved examples in pgvector."""

    def __init__(self, session: Session, scope: TenantScope, dictionary: Dictionary,
                 embedder: Embedder) -> None:  # fmt: skip
        self.session, self.scope, self.embedder = session, scope, embedder
        self.dictionary = dictionary
        self._fields: list[Example] | None = None

    @property
    def fields(self) -> list[Example]:
        """Dictionary fields, embedded on first search (inside the pipeline's guarded
        retrieval step). With the gateway embedder they're embedded once per process."""
        if self._fields is None:
            if not isinstance(self.embedder, GatewayEmbedder):
                self._fields = field_examples(self.dictionary, self.embedder)
            else:
                key = (self.embedder.name, self.dictionary.version)
                if key not in _FIELD_CACHE:
                    _FIELD_CACHE[key] = field_examples(self.dictionary, self.embedder)
                self._fields = _FIELD_CACHE[key]
        return self._fields

    def search(self, vector: Sequence[float], kind: str, k: int) -> list[Hit]:
        if kind == "field":
            from claims_onboarding.mapping.retrieval import MemoryIndex

            return MemoryIndex(self.fields).search(vector, kind, k)
        literal = "[" + ",".join(f"{x:.7g}" for x in vector) + "]"
        rows = self.session.execute(
            text("SELECT target, text, 1 - (embedding <=> CAST(:v AS vector)) AS similarity "
                 "FROM claims.mapping_examples WHERE tenant_id = :t AND embedder = :e "
                 "ORDER BY embedding <=> CAST(:v AS vector) LIMIT :k"),
            {"v": literal, "t": self.scope.tenant_id, "e": self.embedder.name[:100], "k": k},
        ).all()  # fmt: skip
        return [Hit("approved", r.target, r.text, float(r.similarity)) for r in rows]


class DbCache:
    """Model answers reused from an earlier run with the same prompt hash (same file
    contents, model and prompt version) in this tenant, so a re-run costs nothing."""

    def __init__(self, session: Session, scope: TenantScope) -> None:
        self.session, self.scope = session, scope

    def get(self, key: str) -> dict[str, Any] | None:
        run = self.session.scalar(
            self.scope.apply(select(MappingRun), MappingRun)
            .where(MappingRun.cache_key == key).order_by(MappingRun.created_at.desc()).limit(1)
        )  # fmt: skip
        llm = run.result.get("llm") if run is not None else None
        return llm if llm and not llm.get("error") else None

    def put(self, key: str, value: dict[str, Any]) -> None:
        """Stored with the run itself (``MappingRun.result["llm"]``)."""


log = logging.getLogger(__name__)


def run(
    session: Session,
    scope: TenantScope,
    actor: User,
    file_id: uuid.UUID,
    *,
    signals: Sequence[str] = ALL_SIGNALS,
    alias: str = llm_module.DEFAULT_ALIAS,
    gateway: Any = None,  # noqa: ANN401 - a Gateway (tests pass a fake)
    embedder: Embedder | None = None,
    only_columns: Sequence[int] | None = None,
) -> MappingRun:
    file = service.get_file(session, scope, file_id)
    if file.status != FileStatus.MASKED:
        raise Conflict(f"suggestions are made for a masked file (this one is {file.status})")
    if only_columns is None:  # a recurring file: only what changed (the rest is carried)
        from claims_onboarding.recurring import service as recurring  # noqa: PLC0415

        check = recurring.get_check(session, scope, file.id)
        if check is not None:
            only_columns = recurring.changed_positions(check)
            if not only_columns:
                raise Conflict(
                    "every column of this file is already settled: carried from the "
                    "approved mapping, or left out of the standard layout"
                )
    context = build_model_context(session, scope, file.id)
    positions = list(range(len(context["headers"])))
    if only_columns is not None:  # recurring files (Phase 8): only the renamed and new columns
        positions = sorted({i for i in only_columns if 0 <= i < len(positions)})
        context = {
            "headers": [context["headers"][i] for i in positions],
            "sample_rows": [[row[i] if i < len(row) else "" for i in positions]
                            for row in context["sample_rows"]],
            "no_sample_columns": [positions.index(i) for i in context.get("no_sample_columns", [])
                                  if i in positions],
        }  # fmt: skip
    dictionary = load_dictionary()
    emb = embedder or get_embedder()
    index = PgIndex(session, scope, dictionary, emb) if "retrieval" in signals else None
    result = run_pipeline(context, dictionary, signals=signals, index=index, embedder=emb,
                          alias=alias, gateway=gateway, cache=DbCache(session, scope),
                          source=str(file.id))  # fmt: skip
    note = llm_module.model_call_note(result.llm, signals)
    log.info("mapping.model_call", extra={"fields": {
        "file_id": str(file.id), "changed_columns": len(positions),
        "total_columns": len(context["headers"]) if only_columns is None else None,
        "signals": list(signals), "provider_decision": {"alias": alias,
                                                        "model": note.get("model") or None},
        "called": note["called"], "fallback_reason": note["reason"],
        "detail": note["detail"]}})  # fmt: skip
    record = _save_run(session, scope, actor, file, result, note)
    columns = service.file_columns(session, scope, file.id)
    for s in result.suggestions:
        if s.decision != "suggest" or s.target is None:
            continue
        mapping = service.suggest_mapping(
            session, scope, actor, file.id, file_column_id=columns[positions[s.column]].id,
            target_field=s.target, confidence=round(s.confidence, 3), model=record.config[:200],
        )  # fmt: skip
        mapping.reason, mapping.sources, mapping.run_id = s.reason, s.sources, record.id
    session.flush()
    service.transition(session, scope, actor, file.id, FileStatus.MAPPED)
    return record


def _save_run(session: Session, scope: TenantScope, actor: User, file: ClaimsFile,
              result: PipelineResult, note: dict[str, Any]) -> MappingRun:  # fmt: skip
    llm = result.llm
    data = result.to_json()
    data["column_texts"] = result.column_texts  # readable headers + shapes, no values
    data["model_call"] = note  # called, or why not: never silent (ADR 0025)
    record = MappingRun(
        id=uuid.uuid4(), tenant_id=scope.tenant_id, file_id=file.id, config=result.config[:200],
        model=(llm.model or None) if llm else None, cache_key=llm.cache_key if llm else None,
        result=data, input_tokens=llm.input_tokens if llm and not llm.cached else 0,
        output_tokens=llm.output_tokens if llm and not llm.cached else 0,
        cost_usd=Decimal(str(llm.cost_usd)) if llm and llm.cost_usd and not llm.cached else None,
        latency_ms=Decimal(str(sum(result.timings_ms.values()))), created_by=actor.id,
    )  # fmt: skip
    session.add(record)
    session.flush()
    counts: dict[str, int] = {}
    for s in result.suggestions:
        counts[s.decision] = counts.get(s.decision, 0) + 1
    audit(session, "claims.mapping.run", tenant_id=scope.tenant_id, user_id=actor.id,
          resource_type="claims_file", resource_id=str(file.id),
          details={"run_id": str(record.id), "config": record.config, "model": record.model,
                   "outcomes": counts, "model_error": bool(llm and llm.error),
                   "withheld": len(llm.withheld) if llm else 0,
                   "cached": bool(llm and llm.cached)})  # fmt: skip
    return record


def latest_run(session: Session, scope: TenantScope, file_id: uuid.UUID) -> MappingRun:
    service.get_file(session, scope, file_id)
    record = session.scalar(scope.apply(select(MappingRun), MappingRun)
                            .where(MappingRun.file_id == file_id)
                            .order_by(MappingRun.created_at.desc()).limit(1))  # fmt: skip
    if record is None:
        raise NotFound("no suggestions have been made for this file yet")
    return record


# ---------------------------------------------------------------- decisions


class Decision(BaseModel):
    file_column_id: uuid.UUID
    action: Literal["approve", "reject", "edit"]
    target: str | None = Field(default=None, max_length=100)  # for "edit"


def decide(session: Session, scope: TenantScope, actor: User, file_id: uuid.UUID,
           decisions: Sequence[Decision], *,
           embedder: Embedder | None = None) -> list[ColumnMapping]:  # fmt: skip
    """Apply each decision in order (all or nothing: the caller commits)."""
    file = service.get_file(session, scope, file_id)
    columns = {c.id: c for c in service.file_columns(session, scope, file.id)}
    targets = {f.name for f in load_dictionary().fields} | {UNMAPPED}
    record = session.scalar(scope.apply(select(MappingRun), MappingRun)
                            .where(MappingRun.file_id == file.id)
                            .order_by(MappingRun.created_at.desc()).limit(1))  # fmt: skip
    texts: list[str] = record.result.get("column_texts", []) if record else []
    changed: list[ColumnMapping] = []
    for d in decisions:
        column = columns.get(d.file_column_id)
        if column is None:
            raise NotFound("file column not found")
        current = session.scalars(scope.apply(select(ColumnMapping), ColumnMapping).where(
            ColumnMapping.file_column_id == column.id)).all()  # fmt: skip
        pending = [m for m in current if m.status == MappingStatus.SUGGESTED]
        if d.action in ("approve", "reject"):
            if len(pending) != 1:
                raise Conflict(f"column {column.header!r} has no pending suggestion to "
                               f"{d.action}; use edit to choose a target")  # fmt: skip
            m = service.decide_mapping(session, scope, actor, pending[0].id,
                                       approve=d.action == "approve")  # fmt: skip
            changed.append(m)
            continue
        if d.target not in targets:
            raise Conflict(f"unknown target {d.target!r}")
        for m in current:  # the analyst's choice replaces any other decision on the column
            if m.target_field != d.target and m.status != MappingStatus.REJECTED:
                changed.append(service.decide_mapping(session, scope, actor, m.id, approve=False))
        same = next((m for m in current if m.target_field == d.target), None)
        if same is None:
            same = service.suggest_mapping(
                session, scope, actor, file.id, file_column_id=column.id, target_field=d.target
            )
            same.reason = "Chosen by the analyst."
        if same.status != MappingStatus.APPROVED:
            same = service.decide_mapping(session, scope, actor, same.id, approve=True)
        changed.append(same)
    _sync_examples(session, scope, file, changed, texts, embedder)
    return changed


def _sync_examples(session: Session, scope: TenantScope, file: ClaimsFile,
                   mappings: Sequence[ColumnMapping], texts: Sequence[str],
                   embedder: Embedder | None) -> None:  # fmt: skip
    """Approved -> a retrieval example; no longer approved -> removed."""
    positions = {c.id: c.position for c in service.file_columns(session, scope, file.id)}
    new: list[ColumnMapping] = []
    for m in {m.id: m for m in mappings}.values():
        if m.status == MappingStatus.APPROVED:
            new.append(m)
        else:
            session.execute(
                delete(MappingExample).where(
                    MappingExample.tenant_id == scope.tenant_id, MappingExample.mapping_id == m.id
                )
            )
    new = [m for m in new if positions[m.file_column_id] < len(texts)]
    if not new:
        session.flush()
        return
    emb = embedder or get_embedder()
    try:
        vectors = emb.embed([texts[positions[m.file_column_id]] for m in new], "query")
    except (GatewayError, CallRefused) as exc:
        # Learning from an approval is an optimisation: a rate-limited or capped embedding
        # provider must not fail the approval itself. The decision stands; the example is
        # simply not stored, and the audit log says so.
        audit(session, "claims.mapping.learning_skipped", tenant_id=scope.tenant_id,
              resource_type="claims_file", resource_id=str(file.id),
              details={"mappings": len(new), "error": type(exc).__name__})  # fmt: skip
        session.flush()
        return
    for m, v in zip(new, vectors, strict=True):
        exists = session.scalar(scope.apply(select(MappingExample.id), MappingExample)
                                .where(MappingExample.mapping_id == m.id))  # fmt: skip
        if exists is None:
            session.add(MappingExample(
                id=uuid.uuid4(), tenant_id=scope.tenant_id, client_id=file.client_id,
                mapping_id=m.id, target=m.target_field, text=texts[positions[m.file_column_id]],
                embedder=emb.name[:100], embedding=v))  # fmt: skip
    session.flush()


# ---------------------------------------------------------------- the analyst's view


def view(session: Session, scope: TenantScope, file_id: uuid.UUID) -> dict[str, Any]:
    """One row per column: the latest run's outcome (decision, confidence, candidates,
    reason) next to the column's current mapping. Values never appear."""
    file = service.get_file(session, scope, file_id)
    record = session.scalar(scope.apply(select(MappingRun), MappingRun)
                            .where(MappingRun.file_id == file.id)
                            .order_by(MappingRun.created_at.desc()).limit(1))  # fmt: skip
    has_mappings = session.scalar(scope.apply(select(ColumnMapping.id), ColumnMapping)
                                  .where(ColumnMapping.file_id == file.id).limit(1))  # fmt: skip
    if record is None and has_mappings is None:
        raise NotFound("no suggestions have been made for this file yet")
    by_position = {s["column"]: s for s in record.result.get("suggestions", [])} if record else {}
    mappings = session.scalars(scope.apply(select(ColumnMapping), ColumnMapping)
                               .where(ColumnMapping.file_id == file.id)
                               .order_by(ColumnMapping.created_at)).all()  # fmt: skip
    rank = {MappingStatus.APPROVED: 0, MappingStatus.SUGGESTED: 1, MappingStatus.REJECTED: 2}
    current: dict[uuid.UUID, ColumnMapping] = {}
    for m in mappings:
        held = current.get(m.file_column_id)
        if held is None or rank[MappingStatus(m.status)] <= rank[MappingStatus(held.status)]:
            current[m.file_column_id] = m
    rows = []
    for column in service.file_columns(session, scope, file.id):
        s = by_position.get(column.position, {})
        cm = current.get(column.id)
        rows.append({
            "file_column_id": column.id, "position": column.position, "header": column.header,
            "decision": s.get("decision", "abstain"), "target": s.get("target"),
            "confidence": s.get("confidence", 0.0), "candidates": s.get("candidates", []),
            "reason": s.get("reason", ""), "sources": s.get("sources", {}),
            "carried_from_version": (cm.sources or {}).get("carried_from_version") if cm else None,
            "mapping": None if cm is None else {
                "id": cm.id, "target_field": cm.target_field, "status": cm.status,
                "confidence": None if cm.confidence is None else float(cm.confidence),
                "model": cm.model, "decided_at": cm.decided_at,
            },
        })  # fmt: skip
    llm = (record.result.get("llm") or {}) if record else {}
    run = None if record is None else {
        "id": record.id, "config": record.config, "model": record.model,
        "created_at": record.created_at, "input_tokens": record.input_tokens,
        "output_tokens": record.output_tokens,
        "latency_ms": None if record.latency_ms is None else float(record.latency_ms),
        "model_error": llm.get("error"), "cached": record.input_tokens == 0 and bool(llm),
        "withheld": llm.get("withheld", []),
    }  # fmt: skip
    return {"file_id": file.id, "file_status": file.status, "run": run, "columns": rows}
