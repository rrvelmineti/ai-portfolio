"""Live numbers for ``/ui/metrics``: this tenant's own counts from the database.

Counts, durations and token totals only: no claim value, heading, file name or question
text. Sections that depend on rows the database no longer has (the audit log keeps 7 days)
say so. Anything priced is an estimate at the committed paid rates and is labelled so."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from statistics import median
from typing import Any

from ai_platform_auth import TenantScope
from ai_platform_auth.models import AuditLog
from ai_platform_observability.models import LlmCall
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from claims_onboarding.models import (
    ClaimsFile,
    FileStatus,
    RecurringCheck,
    RecurringOutcome,
    RuleDefinition,
    RuleResult,
)
from claims_onboarding.showcase.prices import estimate_usd, load_prices

READY = (FileStatus.READY_FOR_SIGNOFF, FileStatus.ACCEPTED, FileStatus.LIVE)


def _scoped(scope: TenantScope, stmt: Any, model: Any) -> Any:  # noqa: ANN401
    """``scope.apply`` for a multi-column select (its signature only types one column)."""
    return scope.apply(stmt, model)


def _quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1)]


def _files(session: Session, scope: TenantScope) -> dict[str, Any]:
    rows: Sequence[Any] = session.execute(_scoped(
        scope, select(ClaimsFile.status, func.count(),
                      func.coalesce(func.sum(ClaimsFile.row_count), 0))
        .group_by(ClaimsFile.status), ClaimsFile)).all()  # fmt: skip
    by_status = {str(s): int(n) for s, n, _ in rows}
    processed = sum(n for s, n in by_status.items() if s != FileStatus.RECEIVED)
    row_total = sum(int(r) for s, _, r in rows if s != FileStatus.RECEIVED)
    return {"processed": processed, "rows": row_total, "by_status": by_status}


def _time_to_ready(session: Session, scope: TenantScope) -> dict[str, Any]:
    """Seconds from a file arriving to its first ready status, from the audit trail."""
    first = (
        _scoped(scope, select(AuditLog.resource_id, func.min(AuditLog.created_at).label("at"))
                    .where(AuditLog.action == "claims.file.status_changed",
                           AuditLog.details["to"].astext.in_([str(s) for s in READY]))
                    .group_by(AuditLog.resource_id), AuditLog).subquery())  # fmt: skip
    rows: Sequence[Any] = session.execute(
        select(first.c.at, ClaimsFile.created_at)
        .join(ClaimsFile, func.cast(ClaimsFile.id, first.c.resource_id.type) == first.c.resource_id)
        .where(ClaimsFile.tenant_id == scope.tenant_id)).all()  # fmt: skip
    secs = [max(0.0, (at - made).total_seconds()) for at, made in rows]
    return {"files": len(secs), "median_seconds": median(secs) if secs else None,
            "p90_seconds": _quantile(secs, 0.9),
            "note": "from the audit trail, which keeps 7 days; seeded demo files arrive and "
                    "finish within seconds, so this shows the platform's own time, "
                    "not a client's waiting time"}  # fmt: skip


def _recurring(session: Session, scope: TenantScope) -> dict[str, Any]:
    checks = session.scalars(scope.apply(select(RecurringCheck), RecurringCheck)).all()
    outcomes = Counter(c.outcome for c in checks)
    reasons: Counter[str] = Counter()
    for c in checks:
        if c.outcome in (RecurringOutcome.EXCEPTION, RecurringOutcome.REONBOARDING):
            reasons.update({str(r.get("kind")) for r in c.reasons})
    total = len(checks)
    auto = outcomes[RecurringOutcome.AUTO_ACCEPTED]
    return {"files": total, "auto_accepted": auto, "accepted_by_manager": outcomes["accepted"],
            "waiting": (outcomes[RecurringOutcome.EXCEPTION]
                        + outcomes[RecurringOutcome.REONBOARDING]),
            "auto_accept_rate": (auto / total) if total else None,
            "exceptions_by_reason": dict(reasons.most_common())}  # fmt: skip


def _rule_failures(session: Session, scope: TenantScope) -> dict[str, Any]:
    rows: Sequence[Any] = session.execute(_scoped(
        scope, select(RuleResult.severity, RuleDefinition.rule_key, RuleDefinition.target_field,
               func.count(), func.sum(RuleResult.failed_rows))
        .join(RuleDefinition, (RuleDefinition.tenant_id == RuleResult.tenant_id)
              & (RuleDefinition.id == RuleResult.rule_definition_id))
        .where(RuleResult.failed_rows > 0)
        .group_by(RuleResult.severity, RuleDefinition.rule_key, RuleDefinition.target_field),
        RuleResult)).all()  # fmt: skip
    by_severity: Counter[str] = Counter()
    for sev, _key, _field, files, _failed in rows:
        by_severity[str(sev)] += int(files)
    top = sorted(rows, key=lambda r: (-int(r[3]), str(r[1])))[:5]
    return {"failing_rule_results": sum(by_severity.values()), "by_severity": dict(by_severity),
            "top_rules": [{"rule": str(r[1]), "field": str(r[2]), "files": int(r[3]),
                           "failed_rows": int(r[4])} for r in top]}  # fmt: skip


def _ai(session: Session, scope: TenantScope, files: dict[str, Any]) -> dict[str, Any]:
    try:
        as_of, table = load_prices()
    except OSError:  # no price table in this build: calls are counted, nothing is estimated
        as_of, table = "unavailable", {}
    rows: Sequence[Any] = session.execute(_scoped(
        scope, select(LlmCall.provider, LlmCall.model, LlmCall.operation, LlmCall.status,
                      func.count(),
               func.coalesce(func.sum(LlmCall.input_tokens), 0),
               func.coalesce(func.sum(LlmCall.output_tokens), 0),
               func.coalesce(func.sum(LlmCall.cost_usd), 0),
               func.count().filter(LlmCall.cost_unknown.is_(True)))
        .group_by(LlmCall.provider, LlmCall.model, LlmCall.operation, LlmCall.status),
        LlmCall)).all()  # fmt: skip
    lat = [float(x) for x in session.scalars(_scoped(scope, select(LlmCall.latency_ms), LlmCall))]
    calls = sum(int(r[4]) for r in rows)
    errors = sum(int(r[4]) for r in rows if r[3] == "error")
    actual = sum(float(r[7]) for r in rows)
    est, unpriced = 0.0, 0
    models: dict[str, int] = Counter()
    for prov, model, op, _st, n, tin, tout, _cost, _unk in rows:
        models[f"{prov}/{model}"] += int(n)
        price = table.get((str(prov), str(model)))
        if price is None or op != "complete":
            unpriced += int(n)
        else:
            est += estimate_usd(price, int(tin), int(tout))
    processed, row_total = files["processed"], files["rows"]
    return {"calls": calls, "errors": errors, "models": dict(models),
            "latency_ms_p50": _quantile(lat, 0.5), "latency_ms_p95": _quantile(lat, 0.95),
            "actual_cost_usd": actual,
            "actual_cost_note": "the free tiers have no price in the gateway, so this is 0 or "
                                "empty by design (\"no price recorded\"), not a measured saving.",
            "estimated_paid_usd": est, "estimate_as_of": as_of, "calls_not_priced": unpriced,
            "estimated_per_file_usd": est / processed if processed else None,
            "estimated_per_1000_rows_usd": est / row_total * 1000 if row_total else None,
            "estimate_note": "ESTIMATE: tokens recorded in llm_calls at the committed paid "
                             "list prices (docs/prices.json), averaged over every processed "
                             "file in this tenant; the demo itself pays nothing."}  # fmt: skip


def live_metrics(session: Session, scope: TenantScope) -> dict[str, Any]:
    files = _files(session, scope)
    return {"files": files, "time_to_ready": _time_to_ready(session, scope),
            "recurring": _recurring(session, scope), "rules": _rule_failures(session, scope),
            "ai": _ai(session, scope, files)}  # fmt: skip
