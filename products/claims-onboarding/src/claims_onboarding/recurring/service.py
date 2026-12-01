"""Recurring feeds: carry the approved mapping, check the file, accept or raise exceptions
(Phase 8; ADR 0020).

A *recurring* file is any file of a client that already has an approved mapping version (the
feed is the client). After intake masks it, ``on_ingested``:

1. compares its columns with the version (``schema``): unchanged columns **carry** their
   approved mapping with no model call; renamed and new columns go to Phase 5 suggestion and
   an analyst; if more than the configured share changed it is a re-onboarding with nothing
   carried;
2. if nothing needs suggesting, runs the rules; ``after_rules`` then profiles the file (counts
   only), compares it with the client's last accepted files (``drift``) and decides:
   no reasons and auto-accept allowed for the tenant -> ``accepted`` by ``system:recurring``;
   anything else -> an exception with the reasons listed, for a person.

A manager clears an exception with ``accept_exception`` (four-eyes: not someone who approved a
mapping on that file). Nothing here reads a value into a report: reasons carry counts, rates,
target-field names and headings.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

from ai_platform_auth import Conflict, PermissionDenied, Role, TenantScope, User, audit
from ai_platform_auth.models import Tenant
from ai_platform_auth.service import role_allows
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from claims_onboarding import service
from claims_onboarding.models import (
    ClaimsFile,
    Client,
    ColumnMapping,
    FileProfile,
    FileRow,
    FileStatus,
    MappingRun,
    MappingStatus,
    RecurringCheck,
    RecurringOutcome,
    RuleResult,
    Severity,
    VersionKind,
)
from claims_onboarding.models import ClientMappingVersion as Version
from claims_onboarding.recurring import config as cfg
from claims_onboarding.recurring import drift as drift_mod
from claims_onboarding.recurring import schema as schema_mod
from claims_onboarding.recurring.config import Limits
from claims_onboarding.recurring.schema import FileColumnInfo, SchemaDiff, VersionColumn
from claims_onboarding.status import check_transition

SYSTEM_USERNAME = "system:recurring"
UNUSABLE_PASSWORD_HASH = "!"  # noqa: S105 - not a secret: no password ever verifies against it
MIN_NOTE = 5

# What a reason means for the person looking at it, and what they do about it.
NEXT_STEP = {
    "reonboarding": "Too many columns changed: review every mapping on the Mapping screen, then "
                    "the normal sign-off applies.",
    "schema_renamed": "Check the suggested mapping for the renamed column (analyst), run the "
                      "rules, then a manager accepts.",
    "schema_added": "Check the suggested mapping for the new column (analyst), run the rules, "
                    "then a manager accepts.",
    "schema_removed": "A mapped column is gone: ask the client, or confirm it is expected.",
    "format_changed": "Confirm the client's parse settings (date format, amount style) for this "
                      "column on the Intake screen, re-run the rules, then a manager accepts.",
    "drift_rows": "The row count is far from the recent files: check it is expected.",
    "drift_blank": "A field is blank far more or less often than before: check the extract.",
    "drift_distinct": "A field has far more or fewer distinct values than before.",
    "drift_failed_rules": "A larger share of rules failed than in recent files.",
    "blockers": "Blocker rules failed: send the corrected-file letter to the client.",
    "no_baseline": "Not enough accepted files to compare with: a manager decides.",
    "suggestions_unavailable": "The mapping suggestions could not be made: run them on the "
                               "Mapping screen, or choose the targets by hand.",
    "auto_accept_off": "Every check passed; auto-accept is off for this tenant, so a manager "
                       "accepts it.",
}  # fmt: skip
SCHEMA_REASONS = {
    schema_mod.RENAMED: "schema_renamed",
    schema_mod.ADDED: "schema_added",
    schema_mod.REMOVED: "schema_removed",
    schema_mod.FORMAT_CHANGED: "format_changed",
}


WAITING = (RecurringOutcome.EXCEPTION, RecurringOutcome.REONBOARDING)  # needs a person
DONE_STATUSES = (FileStatus.ACCEPTED, FileStatus.ISSUES_SENT, FileStatus.LIVE)


class AcceptFourEyes(PermissionDenied):
    """The person who approved one of a recurring file's mappings may not accept its exceptions."""

    def __init__(self) -> None:
        super().__init__("four-eyes: you approved a mapping on this file, so another manager "
                         "must accept it")  # fmt: skip


def _now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------- the system actor


def system_user(session: Session, tenant_id: uuid.UUID) -> User:
    """The non-login ``system:recurring`` account (it can never sign in), created if missing."""
    user = session.scalar(select(User).where(User.tenant_id == tenant_id,
                                             User.username == SYSTEM_USERNAME))  # fmt: skip
    if user is None:
        user = User(id=uuid.uuid4(), tenant_id=tenant_id, username=SYSTEM_USERNAME,
                    email="system-recurring@example.invalid", password_hash=UNUSABLE_PASSWORD_HASH,
                    role=Role.ANALYST, is_active=False)  # fmt: skip
        session.add(user)
        session.flush()
    return user


def _audit(session: Session, scope: TenantScope, actor: User, action: str, resource: uuid.UUID,
           **details: Any) -> None:  # noqa: ANN401  # fmt: skip
    audit(session, action, tenant_id=scope.tenant_id, user_id=actor.id,
          resource_type="claims_file", resource_id=str(resource),
          details={k: v for k, v in details.items() if v is not None})  # fmt: skip


# ---------------------------------------------------------------- versions


def latest_version(session: Session, scope: TenantScope, client_id: uuid.UUID) -> Version | None:
    stmt = scope.apply(select(Version), Version).where(Version.client_id == client_id)
    return session.scalars(stmt.order_by(Version.version.desc()).limit(1)).first()


def get_check(session: Session, scope: TenantScope, file_id: uuid.UUID) -> RecurringCheck | None:
    return session.scalars(scope.apply(select(RecurringCheck), RecurringCheck)
                           .where(RecurringCheck.file_id == file_id)).first()  # fmt: skip


def changed_positions(check: RecurringCheck) -> list[int]:
    """Positions of the columns a person has to settle: renamed and new headings."""
    return sorted(c["position"] for c in check.schema_diff.get("columns", [])
                  if c.get("kind") in (schema_mod.RENAMED, schema_mod.ADDED)
                  and c.get("position") is not None)  # fmt: skip


def file_column_infos(session: Session, scope: TenantScope, file: ClaimsFile,
                      limits: Limits) -> list[FileColumnInfo]:  # fmt: skip
    """Each of the file's columns: heading, position and the shapes of its masked samples."""
    columns = service.file_columns(session, scope, file.id)
    stmt = (
        scope.apply(select(FileRow.masked), FileRow)
        .where(FileRow.file_id == file.id, FileRow.blank.is_(False), FileRow.masked.is_not(None))
        .order_by(FileRow.row_number)
        .limit(schema_mod.SAMPLE_VALUES)
    )
    masked = [m for m in session.scalars(stmt) if m is not None]
    infos = []
    for c in columns:
        values = [str(row[c.position]) for row in masked if c.position < len(row)]
        shapes = schema_mod.shapes_of(values, limits.shape_min_share)
        infos.append(FileColumnInfo(c.header, c.position, shapes))
    return infos


def _approved_targets(
    session: Session, scope: TenantScope, file_id: uuid.UUID
) -> dict[uuid.UUID, str]:
    rows = session.scalars(scope.apply(select(ColumnMapping), ColumnMapping).where(
        ColumnMapping.file_id == file_id, ColumnMapping.status == MappingStatus.APPROVED,
        ColumnMapping.target_field != "unmapped"))  # fmt: skip
    return {m.file_column_id: m.target_field for m in rows}


def version_columns_for(session: Session, scope: TenantScope, file: ClaimsFile,
                        limits: Limits) -> list[dict[str, Any]]:  # fmt: skip
    """The file's columns as a mapping version stores them (target None if left unmapped)."""
    targets = _approved_targets(session, scope, file.id)
    by_position = {c.position: c for c in service.file_columns(session, scope, file.id)}
    out = []
    for info in file_column_infos(session, scope, file, limits):
        col = by_position[info.position]
        out.append({"header": info.header, "position": info.position,
                    "target_field": targets.get(col.id), "shapes": info.shapes})  # fmt: skip
    return out


def create_version(session: Session, scope: TenantScope, actor: User, file: ClaimsFile,
                   kind: VersionKind, limits: Limits | None = None) -> Version:  # fmt: skip
    limits = limits or cfg.load()
    latest = latest_version(session, scope, file.client_id)
    columns = version_columns_for(session, scope, file, limits)
    version = Version(id=uuid.uuid4(), tenant_id=scope.tenant_id, client_id=file.client_id,
                      version=(latest.version if latest else 0) + 1, kind=kind,
                      source_file_id=file.id, columns=columns, created_by=actor.id)  # fmt: skip
    session.add(version)
    session.flush()
    _audit(session, scope, actor, "claims.mapping.version_created", file.id,
           version=version.version, kind=str(kind), columns=len(columns),
           mapped=sum(1 for c in columns if c["target_field"]))  # fmt: skip
    return version


def _version_columns(version: Version) -> list[VersionColumn]:
    return [VersionColumn(c["header"], int(c["position"]), c.get("target_field"),
                          dict(c.get("shapes") or {})) for c in version.columns]  # fmt: skip


# ---------------------------------------------------------------- profiles and baseline


def compute_profile(originals: Mapping[str, Sequence[str]], rows: int, rules_run: int,
                    failing: int) -> dict[str, Any]:  # fmt: skip
    """Counts only: per mapped field the blank share and the distinct count."""
    fields = {}
    for name, values in sorted(originals.items()):
        filled = [v.strip() for v in values if v.strip()]
        n = max(len(values), 1)
        fields[name] = {"blank_share": round(1 - len(filled) / n, 3), "distinct": len(set(filled))}
    return {"rows": rows, "fields": fields, "rules_run": rules_run, "failing_rules": failing}


def save_profile(session: Session, scope: TenantScope, file: ClaimsFile,
                 profile: Mapping[str, Any]) -> FileProfile:  # fmt: skip
    row = session.scalars(scope.apply(select(FileProfile), FileProfile)
                          .where(FileProfile.file_id == file.id)).first()  # fmt: skip
    if row is None:
        row = FileProfile(
            id=uuid.uuid4(),
            tenant_id=scope.tenant_id,
            file_id=file.id,
            client_id=file.client_id,
            rows=0,
            fields={},
            rules_run=0,
            failing_rules=0,
        )
        session.add(row)
    row.rows, row.fields = int(profile["rows"]), dict(profile["fields"])
    row.rules_run, row.failing_rules = int(profile["rules_run"]), int(profile["failing_rules"])
    session.flush()
    return row


def baseline_profiles(session: Session, scope: TenantScope, file: ClaimsFile,
                      limits: Limits) -> list[dict[str, Any]]:  # fmt: skip
    """Profiles of the client's latest accepted files (live or accepted), newest first."""
    rows = session.execute(
        select(FileProfile, ClaimsFile)
        .join(ClaimsFile, ClaimsFile.id == FileProfile.file_id)
        .where(FileProfile.tenant_id == scope.tenant_id, ClaimsFile.tenant_id == scope.tenant_id,
               ClaimsFile.client_id == file.client_id, ClaimsFile.id != file.id,
               ClaimsFile.status.in_([FileStatus.LIVE, FileStatus.ACCEPTED]))
        .order_by(ClaimsFile.status_changed_at.desc(), ClaimsFile.sequence.desc())
        .limit(limits.baseline_max)).all()  # fmt: skip
    return [{"rows": p.rows, "fields": p.fields, "rules_run": p.rules_run,
             "failing_rules": p.failing_rules} for p, _ in rows]  # fmt: skip


# ---------------------------------------------------------------- reasons


def schema_reasons(schema_diff: Mapping[str, Any]) -> list[dict[str, Any]]:
    out = []
    for c in schema_diff.get("columns", []):
        kind = SCHEMA_REASONS.get(c["kind"])
        if kind:
            out.append({"kind": kind, "field": c.get("target_field"),
                        "header": c.get("header") or c.get("old_header")})  # fmt: skip
    return out


def drift_reasons(drift: drift_mod.Drift) -> list[dict[str, Any]]:
    out = [{"kind": f.kind, "field": f.name, "detail": f.detail} for f in drift.flags]
    if drift.no_baseline:
        out.append({"kind": "no_baseline", "detail": {"baseline_files": drift.baseline_files}})
    return out


def reason_counts(reasons: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Reason kind -> how many: all a chat channel ever sees of a file's exceptions."""
    return dict(Counter(str(r["kind"]) for r in reasons))


def blockers_of(session: Session, scope: TenantScope, file_id: uuid.UUID) -> int:
    return int(session.scalar(select(func.count()).select_from(RuleResult).where(
        RuleResult.tenant_id == scope.tenant_id, RuleResult.file_id == file_id,
        RuleResult.severity == Severity.BLOCKER, RuleResult.failed_rows > 0)) or 0)  # fmt: skip


def with_steps(reasons: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{**r, "next_step": NEXT_STEP.get(str(r["kind"]), "")} for r in reasons]


# ---------------------------------------------------------------- the pipeline


def _carry(session: Session, scope: TenantScope, actor: User, file: ClaimsFile, version: Version,
           sd: SchemaDiff) -> int:  # fmt: skip
    """Approve, for each unchanged column, the mapping the version holds. No model is called.
    Each is stored as approved by the system user, with ``sources`` saying where it came from."""
    by_position = {c.position: c for c in service.file_columns(session, scope, file.id)}
    now = _now()
    carried = []
    for d in sd.carries():
        assert d.position is not None and d.target_field is not None  # noqa: S101 - from carries()
        column = by_position[d.position]
        session.add(ColumnMapping(
            id=uuid.uuid4(), tenant_id=scope.tenant_id, file_id=file.id,
            file_column_id=column.id, target_field=d.target_field, status=MappingStatus.APPROVED,
            confidence=None, model=None, suggested_by=actor.id, approved_by=actor.id,
            decided_at=now, reason=f"Carried from mapping v{version.version}",
            sources={"carried_from_version": version.version, "version_id": str(version.id),
                     "rule": "same_heading" if d.kind == schema_mod.UNCHANGED
                     else "same_heading_format_changed"},
        ))  # fmt: skip
        carried.append(d.target_field)
    session.flush()
    _audit(session, scope, actor, "claims.mapping.carried", file.id, version=version.version,
           carried=len(carried), fields=sorted(carried), model_calls=0)  # fmt: skip
    return len(carried)


def on_ingested(session: Session, scope: TenantScope, file: ClaimsFile, ing: Any,  # noqa: ANN401
                *, gateway: Any = None, embedder: Any = None) -> RecurringCheck | None:  # noqa: ANN401  # fmt: skip
    """Called when intake accepted ``file``: do nothing for a client with no approved version;
    otherwise carry, suggest for what changed, and run the rules when nothing needs a person
    first. Returns the check (None if the file isn't recurring)."""
    version = latest_version(session, scope, file.client_id)
    if version is None or file.wrapped_key is None:
        return None
    if (existing := get_check(session, scope, file.id)) is not None:
        return existing
    limits = cfg.load()
    actor = system_user(session, scope.tenant_id)
    sd = schema_mod.diff(_version_columns(version), file_column_infos(session, scope, file, limits))
    service.transition(session, scope, actor, file.id, FileStatus.MASKED)
    check = RecurringCheck(
        id=uuid.uuid4(), tenant_id=scope.tenant_id, file_id=file.id, client_id=file.client_id,
        mapping_version_id=version.id, mapping_version=version.version,
        outcome=RecurringOutcome.EXCEPTION,
        columns=len(sd.columns) - len(sd.of(schema_mod.REMOVED)),
        carried=0, changed=sd.changed, schema_diff=sd.to_json(), drift={}, reasons=[],
    )  # fmt: skip
    session.add(check)
    session.flush()
    if sd.reonboarding(limits.max_changed_share):
        check.outcome = RecurringOutcome.REONBOARDING
        detail = {"changed": sd.changed, "columns": sd.total, "share": round(sd.changed_share, 3)}
        check.reasons = [{"kind": "reonboarding", "detail": detail}]
        _audit(session, scope, actor, "claims.recurring.reonboarding", file.id,
               version=version.version, changed=sd.changed, columns=sd.total)  # fmt: skip
        _notify(session, scope, file, check, previous=set())
        return check
    check.carried = _carry(session, scope, actor, file, version, sd)
    check.reasons = schema_reasons(check.schema_diff)
    pending = sd.needs_suggestion()
    if pending:
        _suggest_changed(session, scope, actor, file, check, [d.position for d in pending
                                                               if d.position is not None],
                         gateway, embedder)  # fmt: skip
        _notify(session, scope, file, check, previous=set())
        return check
    service.transition(session, scope, actor, file.id, FileStatus.MAPPED)
    service.transition(session, scope, actor, file.id, FileStatus.UNDER_REVIEW)
    from claims_onboarding.rules import service as rules  # noqa: PLC0415 - import cycle

    rules.run_rules(session, scope, actor, file.id, ing.file_keys)  # ends in after_rules
    return check


def _suggest_changed(session: Session, scope: TenantScope, actor: User, file: ClaimsFile,
                     check: RecurringCheck, positions: list[int], gateway: Any,  # noqa: ANN401
                     embedder: Any) -> None:  # noqa: ANN401  # fmt: skip
    """Phase 5 suggestions for the renamed and added columns only. If the model is unavailable
    (down, or a usage cap) the file stays masked with a reason, and nothing is lost."""
    from ai_platform_gateway import CallRefused, GatewayError  # noqa: PLC0415

    from claims_onboarding.mapping import service as mapping  # noqa: PLC0415

    try:
        mapping.run(session, scope, actor, file.id, only_columns=positions, gateway=gateway,
                    embedder=embedder)  # fmt: skip
    except CallRefused as exc:  # a usage cap: say so, with when it resets
        detail: dict[str, Any] = {"error": type(exc).__name__, "why": "cap_reached",
                                  "message": exc.message}  # fmt: skip
        if (resets := getattr(exc, "resets_at", None)) is not None:
            detail["resets_at"] = resets.isoformat()
        check.reasons = [*check.reasons, {"kind": "suggestions_unavailable", "detail": detail}]
        return
    except GatewayError as exc:
        check.reasons = [*check.reasons, {"kind": "suggestions_unavailable",
                                           "detail": {"error": type(exc).__name__,
                                                      "why": "provider_down"}}]  # fmt: skip
        return


def after_rules(session: Session, scope: TenantScope, actor: User, file: ClaimsFile,
                originals: Mapping[str, Sequence[str]], *, rows: int, rules_run: int,
                failing: int, blockers: int) -> RecurringCheck | None:  # fmt: skip
    """Called when the rules finished on ``file``: save its profile (counts only), and for a
    recurring file compare it with the baseline and decide (auto-accept, or exceptions)."""
    profile = compute_profile(originals, rows, rules_run, failing)
    save_profile(session, scope, file, profile)
    check = get_check(session, scope, file.id)
    if check is None or check.outcome in (
        RecurringOutcome.AUTO_ACCEPTED,
        RecurringOutcome.ACCEPTED,
    ):
        return check
    limits = cfg.load()
    found = drift_mod.compare(profile, baseline_profiles(session, scope, file, limits), limits)
    check.drift = found.to_json()
    if check.outcome == RecurringOutcome.REONBOARDING:
        check.updated_at = _now()
        return check  # a re-onboarding is signed off like a first file
    previous = {str(r["kind"]) for r in check.reasons}
    reasons = [*schema_reasons(check.schema_diff), *drift_reasons(found)]
    if blockers:
        reasons.append({"kind": "blockers", "detail": {"blocker_rules": blockers}})
    system = system_user(session, scope.tenant_id)
    tenant = session.get(Tenant, scope.tenant_id)
    allowed = tenant is not None and tenant.slug in cfg.auto_accept_tenants()
    if not reasons and allowed:
        check.reasons = []
        _accept(session, scope, system, file, check, auto=True, note=None)
        return check
    if not reasons:
        reasons.append({"kind": "auto_accept_off"})
    check.reasons, check.outcome, check.updated_at = reasons, RecurringOutcome.EXCEPTION, _now()
    session.flush()
    _notify(session, scope, file, check, previous=previous)
    return check


def _accept(session: Session, scope: TenantScope, actor: User, file: ClaimsFile,
            check: RecurringCheck, *, auto: bool, note: str | None) -> None:  # fmt: skip
    check_transition(FileStatus(file.status), FileStatus.ACCEPTED)
    service._set_status(session, scope, actor, file, FileStatus.ACCEPTED)  # noqa: SLF001
    check.outcome = RecurringOutcome.AUTO_ACCEPTED if auto else RecurringOutcome.ACCEPTED
    check.decided_by, check.decided_at, check.updated_at = actor.id, _now(), _now()
    check.note = note
    session.flush()
    _audit(session, scope, actor,
           "claims.recurring.auto_accepted" if auto else "claims.recurring.accepted", file.id,
           version=check.mapping_version, columns=check.columns, carried=check.carried,
           changed=check.changed, reasons=reason_counts(check.reasons) or None,
           note_length=len(note) if note else None)  # fmt: skip


def accept_exception(
    session: Session,
    scope: TenantScope,
    actor: User,
    file_id: uuid.UUID,
    *,
    note: str = "",
    parse_settings_confirmed: bool = False,
) -> RecurringCheck:
    """A manager clears a recurring file's exceptions and accepts it.

    Refused: for a non-manager; for a file with failed blocker rules (it goes back to the
    client); while a mapping suggestion is undecided; for anyone who approved one of its
    mappings (four-eyes); without a note when there is a real reason; and when a format
    changed without the manager confirming the client's parse settings. If the mappings
    differ from the version in force, the next version is created."""
    if not role_allows(actor.role, Role.MANAGER):
        raise PermissionDenied("only a manager (admin) can accept a recurring file")
    file = service._get(session, scope, ClaimsFile, file_id, lock=True)  # noqa: SLF001
    check = get_check(session, scope, file.id)
    if check is None:
        raise Conflict("this isn't a recurring file")
    if check.outcome == RecurringOutcome.REONBOARDING:
        raise Conflict("this file is a re-onboarding: it goes through go-live sign-off")
    if check.outcome != RecurringOutcome.EXCEPTION or file.status != FileStatus.RULES_RUN:
        raise Conflict(f"only a recurring file at rules_run with exceptions can be accepted "
                       f"(this one is {file.status}, {check.outcome})")  # fmt: skip
    kinds = {str(r["kind"]) for r in check.reasons}
    if "blockers" in kinds or blockers_of(session, scope, file.id):
        raise Conflict("blocker rules failed on this file: it goes back to the client "
                       "(issue letter), not to acceptance")  # fmt: skip
    mine = scope.apply(select(ColumnMapping.id), ColumnMapping)
    approved_by_actor = session.scalar(
        mine.where(ColumnMapping.file_id == file.id, ColumnMapping.approved_by == actor.id).limit(1)
    )
    if approved_by_actor is not None:
        raise AcceptFourEyes
    if kinds - {"auto_accept_off"} and len(note.strip()) < MIN_NOTE:
        raise Conflict(f"a note of at least {MIN_NOTE} characters is required: say what you "
                       "checked")  # fmt: skip
    if "format_changed" in kinds and not parse_settings_confirmed:
        raise Conflict("a column's format changed: confirm the client's parse settings for it "
                       "(date format, amount style) before accepting")  # fmt: skip
    limits = cfg.load()
    latest = latest_version(session, scope, file.client_id)
    now_cols = {
        c["target_field"]: norm_header(c["header"])
        for c in version_columns_for(session, scope, file, limits)
        if c["target_field"]
    }
    then_cols = {
        c["target_field"]: norm_header(c["header"])
        for c in (latest.columns if latest else [])
        if c.get("target_field")
    }
    if latest is None or now_cols != then_cols:
        create_version(session, scope, actor, file, VersionKind.RECURRING, limits)
    _accept(session, scope, actor, file, check, auto=False, note=note.strip() or None)
    return check


def norm_header(header: str) -> str:
    return schema_mod.norm_heading(header)


# ---------------------------------------------------------------- sign-off of a first file


def on_signoff_approved(session: Session, scope: TenantScope, actor: User,
                        file: ClaimsFile) -> Version | None:  # fmt: skip
    """The first file to go live fixes mapping v1; a re-onboarding file's sign-off fixes the
    next version and closes its check."""
    latest = latest_version(session, scope, file.client_id)
    check = get_check(session, scope, file.id)
    if latest is None:
        return create_version(session, scope, actor, file, VersionKind.ONBOARDING)
    if check is not None and check.outcome == RecurringOutcome.REONBOARDING:
        version = create_version(session, scope, actor, file, VersionKind.ONBOARDING)
        check.outcome, check.decided_by, check.decided_at = (
            RecurringOutcome.ACCEPTED, actor.id, _now())  # fmt: skip
        check.updated_at = _now()
        session.flush()
        return version
    return None


def backfill_versions(session: Session, scope: TenantScope, actor: User) -> int:
    """Give each client that went live before Phase 8 a v1 from its earliest live file."""
    made = 0
    for client in session.scalars(scope.apply(select(Client), Client)):
        if latest_version(session, scope, client.id) is not None:
            continue
        live = session.scalars(scope.apply(select(ClaimsFile), ClaimsFile).where(
            ClaimsFile.client_id == client.id, ClaimsFile.status == FileStatus.LIVE)
            .order_by(ClaimsFile.sequence).limit(1)).first()  # fmt: skip
        if live is not None:
            create_version(session, scope, actor, live, VersionKind.ONBOARDING)
            made += 1
    return made


# ---------------------------------------------------------------- views


def _item(check: RecurringCheck, file: ClaimsFile, client: Client,
          model: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    return {
        "model_call": model,
        "file_id": file.id, "client_id": client.id, "client_code": client.code,
        "client_name": client.name, "file_sequence": file.sequence, "filename": file.filename,
        "status": str(file.status), "outcome": str(check.outcome),
        "mapping_version": check.mapping_version, "columns": check.columns,
        "carried": check.carried, "changed": check.changed,
        # unchanged columns the approved mapping left unmapped (outside the standard layout):
        # nothing to carry and nothing to settle
        "not_in_layout": max(0, int(check.schema_diff.get("counts", {}).get("unchanged", 0))
                             + int(check.schema_diff.get("counts", {}).get("format_changed", 0))
                             - check.carried),
        "reasons": with_steps(check.reasons), "decided_at": check.decided_at,
        "link": f"/ui/exceptions?file={file.id}",
        "parse_settings": {"date_format": client.date_format, "amount_style": client.amount_style},
    }  # fmt: skip


def exceptions(session: Session, scope: TenantScope) -> list[dict[str, Any]]:
    """Recurring files waiting for a person: exception or re-onboarding, not yet accepted,
    signed off or sent back to the client."""
    rows = session.execute(
        select(RecurringCheck, ClaimsFile, Client)
        .join(ClaimsFile, ClaimsFile.id == RecurringCheck.file_id)
        .join(Client, Client.id == RecurringCheck.client_id)
        .where(RecurringCheck.tenant_id == scope.tenant_id, ClaimsFile.tenant_id == scope.tenant_id,
               Client.tenant_id == scope.tenant_id,
               RecurringCheck.outcome.in_(WAITING),
               ClaimsFile.status.notin_(DONE_STATUSES))
        .order_by(RecurringCheck.created_at, Client.code)).all()  # fmt: skip
    notes = _model_notes(session, scope, [f.id for _, f, _ in rows])
    return [_item(c, f, cl, notes.get(f.id)) for c, f, cl in rows]


def _model_notes(session: Session, scope: TenantScope,
                 file_ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:  # fmt: skip
    """For each file, what its latest mapping run recorded about the model call."""
    if not file_ids:
        return {}
    runs = session.scalars(scope.apply(select(MappingRun), MappingRun)
                           .where(MappingRun.file_id.in_(file_ids))
                           .order_by(MappingRun.created_at.desc())).all()  # fmt: skip
    out: dict[uuid.UUID, dict[str, Any]] = {}
    for r in runs:
        out.setdefault(r.file_id, r.result.get("model_call") or {})
    return out


def recent_auto_accepted(session: Session, scope: TenantScope, *, days: int = 7,
                         limit: int = 20) -> list[dict[str, Any]]:  # fmt: skip
    """Files the system accepted on its own lately, so a person can see what passed unseen."""
    since = _now() - timedelta(days=days)
    rows = session.execute(
        select(RecurringCheck, ClaimsFile, Client)
        .join(ClaimsFile, ClaimsFile.id == RecurringCheck.file_id)
        .join(Client, Client.id == RecurringCheck.client_id)
        .where(RecurringCheck.tenant_id == scope.tenant_id, ClaimsFile.tenant_id == scope.tenant_id,
               Client.tenant_id == scope.tenant_id,
               RecurringCheck.outcome == RecurringOutcome.AUTO_ACCEPTED,
               RecurringCheck.decided_at >= since)
        .order_by(RecurringCheck.decided_at.desc()).limit(limit)).all()  # fmt: skip
    return [_item(c, f, cl) for c, f, cl in rows]


def digest_counts(session: Session, scope: TenantScope, *, hours: int = 24) -> dict[str, Any]:
    """Counts for the daily digest: how many files were auto-accepted, how many became
    exceptions, and why (by reason kind). Nothing else."""
    since = _now() - timedelta(hours=hours)
    checks = session.scalars(scope.apply(select(RecurringCheck), RecurringCheck)
                             .where(RecurringCheck.created_at >= since)).all()  # fmt: skip
    by_reason: Counter[str] = Counter()
    for c in checks:
        if c.outcome in (RecurringOutcome.EXCEPTION, RecurringOutcome.REONBOARDING):
            by_reason.update(reason_counts(c.reasons).keys())
    return {
        "period_hours": hours,
        "auto_accepted": sum(c.outcome == RecurringOutcome.AUTO_ACCEPTED for c in checks),
        "accepted_by_manager": sum(c.outcome == RecurringOutcome.ACCEPTED for c in checks),
        "exceptions": sum(c.outcome == RecurringOutcome.EXCEPTION for c in checks),
        "reonboarding": sum(c.outcome == RecurringOutcome.REONBOARDING for c in checks),
        "by_reason": dict(sorted(by_reason.items())),
    }  # fmt: skip


def median_of(values: Sequence[float]) -> float:
    return float(median(values)) if values else 0.0


# ---------------------------------------------------------------- notifications


def _notify(session: Session, scope: TenantScope, file: ClaimsFile, check: RecurringCheck,
            *, previous: set[str]) -> None:  # fmt: skip
    """Tell chat about a new exception: reason kinds and counts, a link; once per new kind."""
    kinds = {str(r["kind"]) for r in check.reasons}
    if not kinds or not kinds - previous:
        return
    from claims_onboarding.notify import events  # noqa: PLC0415 - import cycle

    extra = {"reasons": reason_counts(check.reasons)}
    events.emit(session, scope, events.EXCEPTION, file, extra=extra)
