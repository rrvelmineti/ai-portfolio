"""Rules in the app: the built-in library, running rules on a file, the no-code builder
with four-eyes approval, and previews (ADR 0015). Tenant-scoped and audited.

- **Built-in library:** the dictionary's rules, created per tenant on first use as active
  version-1 ``built_in`` definitions by ``system`` (audited). Changing one later goes
  through the builder, so through approval.
- **Running:** decrypted original values, in memory only. Each field's column comes from
  the file's *approved* mappings. Date-relative rules use the file's **received date** as
  the as-of date, never the wall clock, so a re-run gives identical results. Examples
  stored with a result are **masked** values only.
- **A required field with no mapped column** is one blocker result, "required field not
  mapped". Rules on an optional field that isn't mapped are skipped and listed.
- **Builder:** a new or changed rule is a draft (the next version of its key) until
  **someone else** approves it. Approval activates it and retires the previous version;
  results keep pointing at the exact version they ran, so they stay reproducible.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any

from ai_platform_auth import Conflict, NotFound, PermissionDenied, TenantScope, User, audit
from sqlalchemy import select
from sqlalchemy.orm import Session

from claims_onboarding import service
from claims_onboarding.ingestion.crypto import FileKeys
from claims_onboarding.models import (
    ClaimsFile,
    Client,
    ColumnMapping,
    FileColumn,
    FileRow,
    FileStatus,
    MappingStatus,
    RuleDefinition,
    RuleKind,
    RuleResult,
    RuleStatus,
)
from claims_onboarding.rules.engine import (
    AMOUNT_STYLES,
    DATE_FORMATS,
    Context,
    Outcome,
    Rule,
    RuleError,
    builtin_rules,
    evaluate,
    rule_key,
    validate,
)
from claims_onboarding.synthetic.dictionary import Dictionary, load_dictionary

MAX_EXAMPLES = 5
NOT_MAPPED = "required field not mapped"
RUNNABLE = frozenset({FileStatus.UNDER_REVIEW, FileStatus.RULES_RUN})


class RuleFourEyes(PermissionDenied):
    """The person who wrote a rule may not approve it."""

    def __init__(self) -> None:
        super().__init__("four-eyes: you created this rule, so someone else must approve it")


def _audit(
    session: Session,
    scope: TenantScope,
    user_id: uuid.UUID | None,
    action: str,
    resource_id: uuid.UUID,
    **details: object,
) -> None:
    audit(
        session,
        action,
        tenant_id=scope.tenant_id,
        user_id=user_id,
        resource_type="claims_rule",
        resource_id=str(resource_id),
        details={
            k: (str(v) if isinstance(v, uuid.UUID) else v)
            for k, v in details.items()
            if v is not None
        },
    )


def as_rule(d: RuleDefinition) -> Rule:
    if d.rule_type is None:  # a Phase 1 definition: plain text only
        from claims_onboarding.rules.engine import parse_text

        return parse_text(d.target_field, d.rule_text, d.severity)
    return Rule(d.target_field, d.rule_type, dict(d.params), d.severity)


# ---------------------------------------------------------------- the built-in library


def ensure_builtin(
    session: Session, scope: TenantScope, dictionary: Dictionary | None = None
) -> int:
    """Create the built-in rules for this tenant if missing; returns how many were added."""
    dictionary = dictionary or load_dictionary()
    have = set(
        session.scalars(
            scope.apply(select(RuleDefinition.rule_key), RuleDefinition).where(
                RuleDefinition.kind == RuleKind.BUILT_IN
            )
        )
    )
    added = 0
    for rule in builtin_rules(dictionary):
        key = rule_key(rule)
        if key in have:
            continue
        d = RuleDefinition(
            id=uuid.uuid4(),
            tenant_id=scope.tenant_id,
            client_id=None,
            rule_key=key,
            version=1,
            kind=RuleKind.BUILT_IN,
            target_field=rule.field,
            rule_text=rule.text(),
            severity=rule.severity,
            status=RuleStatus.ACTIVE,
            created_by=None,
            rule_type=rule.type,
            params=dict(rule.params),
        )
        session.add(d)
        session.flush()
        _audit(
            session,
            scope,
            None,
            "claims.rule.builtin_created",
            d.id,
            rule_key=key,
            version=1,
            actor="system",
            severity=rule.severity,
        )
        added += 1
    return added


def active_rules(
    session: Session, scope: TenantScope, client_id: uuid.UUID | None
) -> list[RuleDefinition]:
    stmt = (
        scope.apply(select(RuleDefinition), RuleDefinition)
        .where(
            RuleDefinition.status == RuleStatus.ACTIVE,
            (RuleDefinition.client_id.is_(None)) | (RuleDefinition.client_id == client_id),
        )
        .order_by(RuleDefinition.target_field, RuleDefinition.rule_key)
    )
    return list(session.scalars(stmt))


# ---------------------------------------------------------------- file data


def _context(session: Session, scope: TenantScope, file: ClaimsFile) -> Context:
    client = service.get_client(session, scope, file.client_id)
    return Context(client.date_format, client.amount_style, received_date(file))


def received_date(file: ClaimsFile) -> date:
    """The as-of date for date-relative rules: the day the file was received (UTC)."""
    return file.created_at.astimezone(UTC).date()


def _columns(
    session: Session,
    scope: TenantScope,
    file: ClaimsFile,
    file_keys: FileKeys,
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """(field -> original values, field -> masked values) through approved mappings."""
    if file.wrapped_key is None:
        raise Conflict("this file was registered without its contents, so rules can't run")
    positions = {
        c.id: c.position
        for c in session.scalars(
            scope.apply(select(FileColumn), FileColumn).where(FileColumn.file_id == file.id)
        )
    }
    approved = session.scalars(
        scope.apply(select(ColumnMapping), ColumnMapping).where(
            ColumnMapping.file_id == file.id,
            ColumnMapping.status == MappingStatus.APPROVED,
            ColumnMapping.target_field != "unmapped",
        )
    )
    where = {m.target_field: positions[m.file_column_id] for m in approved}
    key = file_keys.unwrap(file.wrapped_key)
    rows = session.scalars(
        scope.apply(select(FileRow), FileRow)
        .where(FileRow.file_id == file.id)
        .order_by(FileRow.row_number)
    ).all()
    originals: dict[str, list[str]] = {f: [] for f in where}
    masked: dict[str, list[str]] = {f: [] for f in where}
    for r in rows:
        cells = key.decrypt_row(r.data)
        mcells = r.masked or ["" for _ in cells]
        for f, i in where.items():
            originals[f].append(cells[i])
            masked[f].append(mcells[i])
    return originals, masked


def _examples(outcome: Outcome, masked: Mapping[str, Sequence[str]]) -> list[dict[str, Any]]:
    """Up to five failing rows: row number and the *masked* values involved."""
    fields = [outcome.rule.field]
    if "field" in outcome.rule.params:
        fields.append(outcome.rule.params["field"])
    out = []
    for row in outcome.rows[:MAX_EXAMPLES]:
        out.append({"row": row, "values": {f: masked[f][row - 1] for f in fields if f in masked}})
    return out


# ---------------------------------------------------------------- running


def run_rules(
    session: Session, scope: TenantScope, actor: User, file_id: uuid.UUID, file_keys: FileKeys
) -> dict[str, Any]:
    """Run every active rule on a file (``under_review`` -> ``rules_run``, or a re-run at
    ``rules_run``) and store one result per rule version. Returns a summary and the
    recommended next status."""
    file = service.get_file(session, scope, file_id)
    if file.status not in RUNNABLE:
        raise Conflict(f"rules run on a file under review (this one is {file.status})")
    dictionary = load_dictionary()
    ensure_builtin(session, scope, dictionary)
    if file.status == FileStatus.UNDER_REVIEW:
        service.transition(session, scope, actor, file.id, FileStatus.RULES_RUN)
    originals, masked = _columns(session, scope, file, file_keys)
    ctx = _context(session, scope, file)
    definitions = active_rules(session, scope, file.client_id)
    outcomes = evaluate(originals, [as_rule(d) for d in definitions], ctx, dictionary)
    n_rows = file.row_count or len(next(iter(originals.values()), []))
    skipped: list[dict[str, str]] = []
    blockers = warnings = 0
    for d, outcome in zip(definitions, outcomes, strict=True):
        note = None
        failed = len(outcome.rows)
        if outcome.skipped is not None:
            spec = next((f for f in dictionary.fields if f.name == d.target_field), None)
            if d.rule_type == "required" and spec is not None and spec.required:
                note, failed = NOT_MAPPED, max(n_rows, 1)  # one blocker for the missing field
            else:
                skipped.append({"rule": d.rule_key, "reason": outcome.skipped})
                continue
        result = service.record_rule_result(
            session,
            scope,
            actor,
            file.id,
            rule_definition_id=d.id,
            failed_rows=failed,
            examples=_examples(outcome, masked),
        )
        result.note, result.as_of = note, ctx.as_of
        if failed:
            blockers += d.severity == "blocker"
            warnings += d.severity == "warning"
    session.flush()
    if file.previous_file_id is not None:  # a resubmission: compare with the file it replaces
        from claims_onboarding.letters import compare  # noqa: PLC0415 - import cycle

        compare.compute(session, scope, file.id)
    from claims_onboarding.recurring import service as recurring  # noqa: PLC0415 - import cycle

    # every file gets a counts-only profile; a recurring file is also checked and may be accepted
    recurring.after_rules(session, scope, actor, file, originals, rows=n_rows,
                          rules_run=len(definitions) - len(skipped), failing=blockers + warnings,
                          blockers=blockers)  # fmt: skip
    recommended = FileStatus.ISSUES_SENT if blockers else FileStatus.READY_FOR_SIGNOFF
    _audit(
        session,
        scope,
        actor.id,
        "claims.rules.run",
        file.id,
        as_of=ctx.as_of.isoformat(),
        rules=len(definitions),
        failing_blockers=blockers,
        failing_warnings=warnings,
        skipped=len(skipped),
    )
    return {
        "file_id": file.id,
        "as_of": ctx.as_of,
        "rules": len(definitions),
        "failing_blockers": blockers,
        "failing_warnings": warnings,
        "skipped": skipped,
        "recommended_status": str(recommended),
    }


def results(session: Session, scope: TenantScope, file_id: uuid.UUID) -> list[dict[str, Any]]:
    """Each result with its rule (version, text, field) for the results screen."""
    file = service.get_file(session, scope, file_id)
    found = session.scalars(
        scope.apply(select(RuleResult), RuleResult).where(RuleResult.file_id == file.id)
    ).all()
    defs = {
        d.id: d
        for d in session.scalars(
            scope.apply(select(RuleDefinition), RuleDefinition).where(
                RuleDefinition.id.in_([r.rule_definition_id for r in found])
            )
        )
    }
    out = [
        {
            "rule_id": d.id,
            "rule_key": d.rule_key,
            "version": d.version,
            "kind": d.kind,
            "field": d.target_field,
            "text": d.rule_text,
            "severity": r.severity,
            "failed_rows": r.failed_rows,
            "examples": r.examples,
            "note": r.note,
            "as_of": r.as_of,
        }
        for r in found
        for d in [defs[r.rule_definition_id]]
    ]
    return sorted(out, key=lambda x: (x["field"], x["rule_key"]))


# ---------------------------------------------------------------- formats


def set_formats(
    session: Session,
    scope: TenantScope,
    actor: User,
    client_id: uuid.UUID,
    *,
    date_format: str | None = None,
    amount_style: str | None = None,
) -> Client:
    client = service.get_client(session, scope, client_id)
    if date_format is not None:
        if date_format not in DATE_FORMATS:
            raise Conflict(f"date format must be one of {list(DATE_FORMATS)}")
        client.date_format = date_format
    if amount_style is not None:
        if amount_style not in AMOUNT_STYLES:
            raise Conflict(f"amount style must be one of {list(AMOUNT_STYLES)}")
        client.amount_style = amount_style
    session.flush()
    audit(
        session,
        "claims.client.formats_set",
        tenant_id=scope.tenant_id,
        user_id=actor.id,
        resource_type="claims_client",
        resource_id=str(client.id),
        details={"date_format": client.date_format, "amount_style": client.amount_style},
    )
    return client


# ---------------------------------------------------------------- the builder


def _checked(field: str, type_: str, params: Mapping[str, Any], severity: str) -> Rule:
    dictionary = load_dictionary()
    try:
        return validate(Rule(field, type_, dict(params), severity), dictionary.names)
    except RuleError as exc:
        raise Conflict(str(exc)) from None


def draft_rule(
    session: Session,
    scope: TenantScope,
    actor: User,
    *,
    field: str,
    type_: str,
    params: Mapping[str, Any],
    severity: str,
    client_id: uuid.UUID | None = None,
    rule_key_: str | None = None,
    kind: RuleKind = RuleKind.ANALYST,
    model: str | None = None,
) -> RuleDefinition:
    """A new rule, or the next version of ``rule_key_``, as a draft awaiting approval."""
    rule = _checked(field, type_, params, severity)
    if client_id is not None:
        service.get_client(session, scope, client_id)
    key = rule_key_ or rule_key(rule) + ("" if kind == RuleKind.BUILT_IN else f".{kind}")
    versions = session.scalars(
        scope.apply(select(RuleDefinition), RuleDefinition)
        .where(RuleDefinition.rule_key == key)
        .with_for_update()
    ).all()
    if any(v.status == RuleStatus.DRAFT for v in versions):
        raise Conflict(f"rule {key!r} already has a draft waiting for approval")
    if versions and versions[0].target_field != field:
        raise Conflict("a new version must keep the rule's field")
    d = RuleDefinition(
        id=uuid.uuid4(),
        tenant_id=scope.tenant_id,
        client_id=client_id,
        rule_key=key,
        version=max((v.version for v in versions), default=0) + 1,
        kind=kind,
        target_field=field,
        rule_text=rule.text(),
        severity=severity,
        status=RuleStatus.DRAFT,
        created_by=actor.id,
        rule_type=rule.type,
        params=dict(rule.params),
        model=model,
    )
    session.add(d)
    session.flush()
    _audit(
        session,
        scope,
        actor.id,
        "claims.rule.drafted",
        d.id,
        rule_key=key,
        version=d.version,
        kind=str(kind),
        text=d.rule_text,
        severity=severity,
        model=model,
    )
    return d


def decide_rule(
    session: Session,
    scope: TenantScope,
    actor: User,
    rule_id: uuid.UUID,
    *,
    approve: bool,
    reason: str | None = None,
) -> RuleDefinition:
    """Four-eyes: someone other than the author approves (activating it and retiring the
    previous active version) or rejects (with a reason)."""
    d = session.scalar(
        scope.apply(select(RuleDefinition), RuleDefinition)
        .where(RuleDefinition.id == rule_id)
        .with_for_update()
    )
    if d is None:
        raise NotFound("rule not found")
    if d.status != RuleStatus.DRAFT:
        raise Conflict(f"only a draft can be decided (this rule is {d.status})")
    if d.created_by == actor.id:
        raise RuleFourEyes
    if not approve and not (reason or "").strip():
        raise Conflict("rejecting a rule needs a reason")
    now = datetime.now(UTC)
    if approve:
        for old in session.scalars(
            scope.apply(select(RuleDefinition), RuleDefinition).where(
                RuleDefinition.rule_key == d.rule_key, RuleDefinition.status == RuleStatus.ACTIVE
            )
        ):
            old.status = RuleStatus.RETIRED
        d.status = RuleStatus.ACTIVE
    else:
        d.status, d.rejected_reason = RuleStatus.REJECTED, (reason or "").strip()[:1000]
    d.decided_by, d.decided_at = actor.id, now
    session.flush()
    _audit(
        session,
        scope,
        actor.id,
        "claims.rule.approved" if approve else "claims.rule.rejected",
        d.id,
        rule_key=d.rule_key,
        version=d.version,
        reason=d.rejected_reason,
    )
    return d


def list_rules(
    session: Session, scope: TenantScope, *, status: str | None = None
) -> list[RuleDefinition]:
    stmt = scope.apply(select(RuleDefinition), RuleDefinition)
    if status is not None:
        stmt = stmt.where(RuleDefinition.status == status)
    return list(session.scalars(stmt.order_by(RuleDefinition.rule_key, RuleDefinition.version)))


def preview(
    session: Session,
    scope: TenantScope,
    file_id: uuid.UUID,
    file_keys: FileKeys,
    *,
    field: str,
    type_: str,
    params: Mapping[str, Any],
    severity: str = "blocker",
) -> dict[str, Any]:
    """What a rule would flag on a file, without saving anything: counts and masked rows."""
    from claims_onboarding.rules.suggest import is_suspicious

    rule = _checked(field, type_, params, severity)
    file = service.get_file(session, scope, file_id)
    originals, masked = _columns(session, scope, file, file_keys)
    (outcome,) = evaluate(originals, [rule], _context(session, scope, file), load_dictionary())
    return {
        "text": rule.text(),
        "rows": (rows := len(next(iter(originals.values()), []))),
        "flagged": len(outcome.rows),
        "suspicious": is_suspicious(len(outcome.rows), rows),
        "skipped": outcome.skipped,
        "examples": _examples(outcome, masked),
    }


# ---------------------------------------------------------------- AI suggestions


def suggest_for_file(
    session: Session,
    scope: TenantScope,
    actor: User,
    file_id: uuid.UUID,
    file_keys: FileKeys,
    *,
    alias: str = "groq-oss",
    gateway: Any = None,  # noqa: ANN401 - a Gateway
) -> dict[str, Any]:
    """Model-proposed rules for a file, each with how many rows it would flag (run locally
    on the original values) and masked examples. Nothing is saved: accepting one is a
    separate ``draft_rule`` call, which still needs a second person's approval."""
    from claims_onboarding.rules.suggest import SUSPICIOUS_LABEL, is_suspicious, profile, suggest

    file = service.get_file(session, scope, file_id)
    dictionary = load_dictionary()
    ensure_builtin(session, scope, dictionary)
    originals, masked = _columns(session, scope, file, file_keys)
    existing = [as_rule(d) for d in active_rules(session, scope, file.client_id)]
    res = suggest(
        profile(masked), dictionary, existing, alias=alias, gateway=gateway, source=str(file.id)
    )
    ctx = _context(session, scope, file)
    outcomes = evaluate(originals, [s.rule for s in res.suggestions], ctx, dictionary)
    n_rows = len(next(iter(originals.values()), []))
    items = []
    for s, o in zip(res.suggestions, outcomes, strict=True):
        suspicious = is_suspicious(len(o.rows), n_rows)
        items.append(
            {
                **s.to_json(),
                "flagged": len(o.rows),
                "rows": n_rows,
                "suspicious": suspicious,
                "warning": SUSPICIOUS_LABEL if suspicious else None,
                "skipped": o.skipped,
                "examples": _examples(o, masked),
            }
        )
    audit(
        session,
        "claims.rules.suggested",
        tenant_id=scope.tenant_id,
        user_id=actor.id,
        resource_type="claims_file",
        resource_id=str(file.id),
        details={
            "model": res.model or alias,
            "suggestions": len(items),
            "invalid": res.invalid,
            "hidden_duplicates": res.hidden_duplicates,
            "suspicious": sum(1 for i in items if i["suspicious"]),
            "error": res.error,
        },
    )
    return {
        "file_id": file.id,
        "model": res.model,
        "error": res.error,
        "invalid": res.invalid,
        "hidden_duplicates": res.hidden_duplicates,
        "suggestions": items,
    }
