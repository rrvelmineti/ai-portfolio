"""Claims onboarding operations: tenant-scoped, guarded and audited (ADR 0009).

Rules every function follows:

- **Tenant scope:** every read goes through ``TenantScope`` (from the access token), and
  another tenant's ids raise ``NotFound`` (404), so existence never leaks.
- **Audit:** every change writes an audit row *in the same transaction*. If the change
  rolls back, so does its audit row. The caller commits.
- **Roles** are checked by the HTTP layer and again here for the go-live sign-off
  (manager = platform ``admin``) and four-eyes, so the rule holds for any caller.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from ai_platform_auth import Conflict, NotFound, PermissionDenied, Role, TenantScope, User, audit
from ai_platform_auth.service import role_allows
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from claims_onboarding.models import (
    Base,
    ClaimsFile,
    Client,
    ColumnMapping,
    FileColumn,
    FileStatus,
    GoLiveSignoff,
    MappingStatus,
    PrivacyReport,
    RuleDefinition,
    RuleKind,
    RuleResult,
    RuleStatus,
    Severity,
    SignoffDecision,
)
from claims_onboarding.models import ClientStatus as CS
from claims_onboarding.status import (
    ACCEPT_ONLY,
    LETTER_ONLY,
    NEEDS_REASON,
    REJECTION_TARGETS,
    SIGNOFF_ONLY,
    InvalidTransition,
    check_transition,
)

MAX_REASON = 1000
WORKFLOW_USERNAME = "system:workflow"  # the non-login actor of automatic status moves
UNUSABLE_PASSWORD_HASH = "!"  # noqa: S105 - no password ever verifies against it
# Files can receive mapping suggestions and decisions only while being mapped/reviewed.
MAPPING_STATUSES = frozenset({FileStatus.MASKED, FileStatus.MAPPED, FileStatus.UNDER_REVIEW})


class FourEyesViolation(PermissionDenied):
    """The person who approved a file's mappings may not sign off its go-live."""

    def __init__(self) -> None:
        super().__init__("four-eyes: you approved mappings on this file, so another manager "
                         "must sign off its go-live")  # fmt: skip


class GuardFailed(Conflict):
    """The file's data doesn't allow this status change yet (409)."""


def _now() -> datetime:
    return datetime.now(UTC)


def _get[M: Base](session: Session, scope: TenantScope, model: type[M], id_: uuid.UUID, *,
                 lock: bool = False) -> M:  # fmt: skip
    stmt = scope.apply(select(model), model).where(model.id == id_)  # type: ignore[attr-defined]
    if lock:
        stmt = stmt.with_for_update()
    row = session.scalar(stmt)
    if row is None:
        raise NotFound(f"{model.__tablename__.removesuffix('s').replace('_', ' ')} not found")
    return row


def _notify(session: Session, scope: TenantScope, event_type: str, file: ClaimsFile) -> None:
    """Queue a notification in this transaction (counts and links only; ADR 0017)."""
    from claims_onboarding.notify import events  # noqa: PLC0415 - import cycle

    events.emit(session, scope, event_type, file)


def _notify_crm(session: Session, scope: TenantScope, client_id: uuid.UUID) -> None:
    """Queue a HubSpot sync of this client (only if HubSpot is configured for this tenant)."""
    from claims_onboarding.crm import events  # noqa: PLC0415 - import cycle

    events.emit_sync(session, scope, client_id)


def _audit(session: Session, scope: TenantScope, actor: User, action: str, resource_type: str,
           resource_id: uuid.UUID, **details: Any) -> None:  # noqa: ANN401  # fmt: skip
    audit(session, action, tenant_id=scope.tenant_id, user_id=actor.id,
          resource_type=resource_type, resource_id=str(resource_id),
          details={k: (str(v) if isinstance(v, uuid.UUID) else v) for k, v in details.items()
                   if v is not None})  # fmt: skip


# ---------------------------------------------------------------- clients


def create_client(session: Session, scope: TenantScope, actor: User, *, code: str, name: str,
                  go_live_target: date | None = None) -> Client:  # fmt: skip
    exists = session.scalar(scope.apply(select(Client.id), Client).where(Client.code == code))
    if exists is not None:
        raise Conflict(f"a client with code {code!r} already exists")
    client = Client(id=uuid.uuid4(), tenant_id=scope.tenant_id, code=code, name=name,
                    status=CS.ONBOARDING, go_live_target=go_live_target,
                    created_by=actor.id)  # fmt: skip
    session.add(client)
    session.flush()
    _audit(session, scope, actor, "claims.client.created", "claims_client", client.id, code=code)
    _notify_crm(session, scope, client.id)
    return client


def list_clients(session: Session, scope: TenantScope) -> Sequence[Client]:
    return session.scalars(scope.apply(select(Client), Client).order_by(Client.code)).all()


def get_client(session: Session, scope: TenantScope, client_id: uuid.UUID) -> Client:
    return _get(session, scope, Client, client_id)


# ---------------------------------------------------------------- files


def register_file(
    session: Session,
    scope: TenantScope,
    actor: User,
    client_id: uuid.UUID,
    *,
    filename: str,
    sha256: str,
    size_bytes: int,
    headers: Sequence[str],
    row_count: int | None = None,
    previous_file_id: uuid.UUID | None = None,
) -> ClaimsFile:
    """Record a file the client sent (metadata and headings only) at status ``received``.

    A resubmission names ``previous_file_id``: a file of the same client that ended at
    ``issues_sent``.
    """
    client = _get(session, scope, Client, client_id, lock=True)  # serialises sequence numbers
    if previous_file_id is not None:
        previous = _get(session, scope, ClaimsFile, previous_file_id)
        if previous.client_id != client.id:
            raise NotFound("previous file not found")  # never confirm another client's file
        if previous.status != FileStatus.ISSUES_SENT:
            raise Conflict("a resubmission must follow a file whose issues were sent "
                           f"(that file is {previous.status})")  # fmt: skip
    last = session.scalar(
        scope.apply(select(func.max(ClaimsFile.sequence)), ClaimsFile)
        .where(ClaimsFile.client_id == client.id)
    )  # fmt: skip
    file = ClaimsFile(
        id=uuid.uuid4(), tenant_id=scope.tenant_id, client_id=client.id,
        sequence=(last or 0) + 1, previous_file_id=previous_file_id, filename=filename,
        sha256=sha256.lower(), size_bytes=size_bytes, row_count=row_count,
        status=FileStatus.RECEIVED, uploaded_by=actor.id,
    )  # fmt: skip
    session.add(file)
    session.flush()
    session.add_all(FileColumn(id=uuid.uuid4(), tenant_id=scope.tenant_id, file_id=file.id,
                               position=i, header=h) for i, h in enumerate(headers))  # fmt: skip
    session.flush()
    _audit(session, scope, actor, "claims.file.registered", "claims_file", file.id,
           client_id=client.id, sequence=file.sequence, columns=len(headers),
           previous_file_id=previous_file_id, status=file.status)  # fmt: skip
    _notify(session, scope, "file.received", file)
    _notify_crm(session, scope, client.id)
    return file


def list_files(session: Session, scope: TenantScope,
               client_id: uuid.UUID | None = None) -> Sequence[ClaimsFile]:  # fmt: skip
    """The tenant's files (or one client's), newest first."""
    stmt = scope.apply(select(ClaimsFile), ClaimsFile)
    if client_id is not None:
        stmt = stmt.where(ClaimsFile.client_id == client_id)
    return session.scalars(stmt.order_by(ClaimsFile.created_at.desc())).all()


def mapping_approvers(session: Session, scope: TenantScope, file_id: uuid.UUID) -> list[str]:
    """Usernames of everyone who approved a mapping on the file (four-eyes at sign-off)."""
    ids = select(ColumnMapping.approved_by).where(
        ColumnMapping.tenant_id == scope.tenant_id, ColumnMapping.file_id == file_id)  # fmt: skip
    return sorted(session.scalars(select(User.username).where(
        User.tenant_id == scope.tenant_id, User.id.in_(ids))))  # fmt: skip


def get_file(session: Session, scope: TenantScope, file_id: uuid.UUID) -> ClaimsFile:
    return _get(session, scope, ClaimsFile, file_id)


def file_columns(session: Session, scope: TenantScope, file_id: uuid.UUID) -> Sequence[FileColumn]:
    return session.scalars(scope.apply(select(FileColumn), FileColumn)
                           .where(FileColumn.file_id == file_id)
                           .order_by(FileColumn.position)).all()  # fmt: skip


def file_mappings(session: Session, scope: TenantScope,
                  file_id: uuid.UUID) -> Sequence[ColumnMapping]:  # fmt: skip
    return session.scalars(scope.apply(select(ColumnMapping), ColumnMapping)
                           .where(ColumnMapping.file_id == file_id)
                           .order_by(ColumnMapping.created_at)).all()  # fmt: skip


def transition(
    session: Session,
    scope: TenantScope,
    actor: User,
    file_id: uuid.UUID,
    target: FileStatus,
    *,
    reason: str | None = None,
) -> ClaimsFile:
    """Move a file to ``target`` if the machine and the data allow it; audited."""
    file = _get(session, scope, ClaimsFile, file_id, lock=True)
    current = FileStatus(file.status)
    if (current, target) in LETTER_ONLY:
        raise InvalidTransition(
            current,
            target,
            "this move happens only when a manager approves "
            "the file's issue letter (POST /files/{id}/letter/approve)",
        )
    if (current, target) in ACCEPT_ONLY:
        raise InvalidTransition(current, target, "this move happens only through the recurring "
                                "accept path (the checks passed, or a manager accepts the "
                                "exceptions)")  # fmt: skip
    if target == FileStatus.LIVE or (current, target) in SIGNOFF_ONLY:
        raise InvalidTransition(current, target, "this move happens only through a go-live "
                                "sign-off (POST /files/{id}/signoff)")  # fmt: skip
    check_transition(current, target)
    reason = (reason or "").strip() or None
    if (current, target) in NEEDS_REASON and reason is None:
        raise InvalidTransition(current, target, f"moving a file from {current} back to "
                                f"{target} needs a reason")  # fmt: skip
    if reason is not None and len(reason) > MAX_REASON:
        raise Conflict(f"reason is longer than {MAX_REASON} characters")
    _check_guards(session, scope, file, target)
    return _set_status(session, scope, actor, file, target, reason=reason)


def _set_status(session: Session, scope: TenantScope, actor: User, file: ClaimsFile,
                target: FileStatus, *, reason: str | None = None) -> ClaimsFile:  # fmt: skip
    previous = file.status
    file.status = target
    file.status_changed_at = _now()
    session.flush()
    _audit(session, scope, actor, "claims.file.status_changed", "claims_file", file.id,
           **{"from": previous, "to": str(target), "reason": reason})  # fmt: skip
    from claims_onboarding.notify.events import EVENT_FOR_STATUS  # noqa: PLC0415 - import cycle

    if (event := EVENT_FOR_STATUS.get(FileStatus(target))) is not None:
        _notify(session, scope, event, file)
    _notify_crm(session, scope, file.client_id)
    return file


def _check_guards(session: Session, scope: TenantScope, file: ClaimsFile,
                  target: FileStatus) -> None:  # fmt: skip
    if target == FileStatus.MASKED:
        report = session.scalar(scope.apply(select(PrivacyReport.id), PrivacyReport).where(
            PrivacyReport.file_id == file.id))  # fmt: skip
        if report is None:
            raise GuardFailed("this file has no privacy report: it must be masked before it "
                              "can move to masked")  # fmt: skip
    elif target == FileStatus.RULES_RUN:
        rows = session.execute(
            select(ColumnMapping.status, func.count())
            .where(ColumnMapping.tenant_id == scope.tenant_id, ColumnMapping.file_id == file.id)
            .group_by(ColumnMapping.status)
        ).all()  # fmt: skip
        counts: dict[str, int] = {status: n for status, n in rows}
        if counts.get(MappingStatus.SUGGESTED, 0):
            raise GuardFailed(f"{counts[MappingStatus.SUGGESTED]} mapping suggestion(s) are "
                              "still undecided: approve or reject each one first")  # fmt: skip
        if not counts.get(MappingStatus.APPROVED, 0):
            raise GuardFailed("no approved mappings: approve at least one before running rules")
    elif target == FileStatus.READY_FOR_SIGNOFF:
        results: list[tuple[str, int]] = [(sev, n) for sev, n in session.execute(
            select(RuleResult.severity, RuleResult.failed_rows)
            .where(RuleResult.tenant_id == scope.tenant_id, RuleResult.file_id == file.id)
        ).all()]  # fmt: skip
        if not results:
            raise GuardFailed("no rule results recorded for this file: run the rules first")
        blockers = [n for severity, n in results if severity == Severity.BLOCKER and n > 0]
        if blockers:
            raise GuardFailed(f"{len(blockers)} blocker rule(s) failed on {sum(blockers)} "
                              "row(s): the file can only move to issues_sent")  # fmt: skip


# ---------------------------------------------------------------- mappings


def suggest_mapping(
    session: Session,
    scope: TenantScope,
    actor: User,
    file_id: uuid.UUID,
    *,
    file_column_id: uuid.UUID,
    target_field: str,
    confidence: Decimal | float | None = None,
    model: str | None = None,
) -> ColumnMapping:
    """Record a suggestion that a column holds ``target_field`` (from a model or a person)."""
    file = _get(session, scope, ClaimsFile, file_id)
    if file.status not in MAPPING_STATUSES:
        raise Conflict(f"mappings can't be added to a file at {file.status}")
    column = _get(session, scope, FileColumn, file_column_id)
    if column.file_id != file.id:
        raise NotFound("file column not found")
    duplicate = session.scalar(
        scope.apply(select(ColumnMapping.id), ColumnMapping)
        .where(ColumnMapping.file_column_id == column.id,
               ColumnMapping.target_field == target_field)
    )  # fmt: skip
    if duplicate is not None:
        raise Conflict(f"column {column.header!r} already has a {target_field!r} mapping")
    mapping = ColumnMapping(
        id=uuid.uuid4(), tenant_id=scope.tenant_id, file_id=file.id, file_column_id=column.id,
        target_field=target_field, status=MappingStatus.SUGGESTED,
        confidence=None if confidence is None else Decimal(str(confidence)), model=model,
        suggested_by=actor.id,
    )  # fmt: skip
    session.add(mapping)
    session.flush()
    _audit(session, scope, actor, "claims.mapping.suggested", "claims_mapping", mapping.id,
           file_id=file.id, target_field=target_field, model=model,
           confidence=None if confidence is None else float(confidence))  # fmt: skip
    return mapping


def decide_mapping(session: Session, scope: TenantScope, actor: User, mapping_id: uuid.UUID, *,
                   approve: bool) -> ColumnMapping:  # fmt: skip
    """Approve or reject a mapping. A decision can be changed while the file is still being
    mapped or reviewed (e.g. after a send-back); every decision is audited."""
    mapping = _get(session, scope, ColumnMapping, mapping_id, lock=True)
    file = _get(session, scope, ClaimsFile, mapping.file_id)
    if file.status not in MAPPING_STATUSES:
        raise Conflict(f"mappings on a file at {file.status} can no longer be changed")
    decision = MappingStatus.APPROVED if approve else MappingStatus.REJECTED
    if mapping.status == decision:
        raise Conflict(f"mapping is already {decision}")
    mapping.status = decision
    mapping.approved_by = actor.id if approve else None
    mapping.rejected_by = None if approve else actor.id
    mapping.decided_at = _now()
    session.flush()
    _audit(session, scope, actor, "claims.mapping.decided", "claims_mapping", mapping.id,
           file_id=file.id, target_field=mapping.target_field, decision=str(decision))  # fmt: skip
    return mapping


# ---------------------------------------------------------------- rules (Phase 6 fills these)


def add_rule_definition(
    session: Session,
    scope: TenantScope,
    actor: User,
    *,
    rule_key: str,
    target_field: str,
    rule_text: str,
    severity: Severity,
    kind: RuleKind = RuleKind.ANALYST,
    client_id: uuid.UUID | None = None,
) -> RuleDefinition:
    """Add the next version of a rule as ``active``, retiring the previous active version."""
    if client_id is not None:
        _get(session, scope, Client, client_id)
    versions = session.scalars(scope.apply(select(RuleDefinition), RuleDefinition)
                               .where(RuleDefinition.rule_key == rule_key)
                               .with_for_update()).all()  # fmt: skip
    for old in versions:
        if old.status == RuleStatus.ACTIVE:
            old.status = RuleStatus.RETIRED
    rule = RuleDefinition(
        id=uuid.uuid4(), tenant_id=scope.tenant_id, client_id=client_id, rule_key=rule_key,
        version=max((v.version for v in versions), default=0) + 1, kind=kind,
        target_field=target_field, rule_text=rule_text, severity=severity,
        status=RuleStatus.ACTIVE, created_by=actor.id,
    )  # fmt: skip
    session.add(rule)
    session.flush()
    _audit(session, scope, actor, "claims.rule.defined", "claims_rule", rule.id,
           rule_key=rule_key, version=rule.version, kind=str(kind),
           severity=str(severity))  # fmt: skip
    return rule


def record_rule_result(
    session: Session,
    scope: TenantScope,
    actor: User,
    file_id: uuid.UUID,
    *,
    rule_definition_id: uuid.UUID,
    failed_rows: int,
    examples: Sequence[dict[str, Any]] = (),
) -> RuleResult:
    """Store one rule's outcome for a file at ``rules_run`` (examples must be masked).

    Running the rules again (e.g. after a rejected sign-off sent the file back to
    ``under_review``) replaces that rule's earlier result; the audit row says so.
    """
    file = _get(session, scope, ClaimsFile, file_id)
    if file.status != FileStatus.RULES_RUN:
        raise Conflict(f"rule results can only be recorded at rules_run (file is {file.status})")
    rule = _get(session, scope, RuleDefinition, rule_definition_id)
    if rule.status != RuleStatus.ACTIVE or rule.client_id not in (None, file.client_id):
        raise Conflict("that rule doesn't apply to this file")
    result = session.scalar(
        scope.apply(select(RuleResult), RuleResult)
        .where(RuleResult.file_id == file.id, RuleResult.rule_definition_id == rule.id)
        .with_for_update()
    )  # fmt: skip
    replaced = result is not None
    if result is None:
        result = RuleResult(id=uuid.uuid4(), tenant_id=scope.tenant_id, file_id=file.id,
                            rule_definition_id=rule.id)  # fmt: skip
        session.add(result)
    result.severity = rule.severity
    result.failed_rows = failed_rows
    result.examples = list(examples)
    session.flush()
    _audit(session, scope, actor, "claims.rule_result.recorded", "claims_rule_result", result.id,
           file_id=file.id, rule_key=rule.rule_key, severity=rule.severity,
           failed_rows=failed_rows, replaced=replaced or None)  # fmt: skip
    return result


# ---------------------------------------------------------------- go-live sign-off


def sign_off(
    session: Session,
    scope: TenantScope,
    actor: User,
    file_id: uuid.UUID,
    *,
    approve: bool,
    reason: str = "",
    return_to: FileStatus | None = None,
) -> GoLiveSignoff:
    """A manager's go-live decision on a file at ``ready_for_signoff``.

    - Approve: the file (and its client) go live. ``reason`` is an optional note.
    - Reject: ``reason`` is required, and ``return_to`` says where the file goes:
      ``under_review`` for an internal fix, or ``issues_sent`` when the client must
      send a corrected file.

    Four-eyes: anyone who approved a mapping on this file may not decide its sign-off.
    The decision and the resulting status change are both audited.
    """
    if not role_allows(actor.role, Role.MANAGER):
        raise PermissionDenied("only a manager (admin) can sign off go-live")
    file = _get(session, scope, ClaimsFile, file_id, lock=True)
    current = FileStatus(file.status)
    if current != FileStatus.READY_FOR_SIGNOFF:
        raise InvalidTransition(current, FileStatus.LIVE, "only a file at ready_for_signoff can "
                                f"be signed off (this one is {current})")  # fmt: skip
    from claims_onboarding.letters import service as letters  # noqa: PLC0415 - import cycle

    if letters.has_pending(session, scope, file.id):
        raise Conflict("an issue letter for an earlier rejection is waiting for approval: "
                       "approve it first")  # fmt: skip
    approved_mapping = session.scalar(
        scope.apply(select(ColumnMapping.id), ColumnMapping)
        .where(ColumnMapping.file_id == file.id, ColumnMapping.approved_by == actor.id).limit(1)
    )  # fmt: skip
    if approved_mapping is not None:
        raise FourEyesViolation
    reason = reason.strip()
    if len(reason) > MAX_REASON:
        raise Conflict(f"reason is longer than {MAX_REASON} characters")
    if approve:
        if return_to is not None:
            raise Conflict("an approved sign-off makes the file live; don't give return_to")
        target = FileStatus.LIVE
    else:
        if not reason:
            raise Conflict("a rejected sign-off needs a reason")
        if return_to not in REJECTION_TARGETS:
            raise Conflict("a rejected sign-off needs return_to: under_review (internal fix) "
                           "or issues_sent (the client must resubmit)")  # fmt: skip
        target = return_to
    check_transition(current, target)
    decision = SignoffDecision.APPROVED if approve else SignoffDecision.REJECTED
    signoff = GoLiveSignoff(
        id=uuid.uuid4(), tenant_id=scope.tenant_id, file_id=file.id, signed_by=actor.id,
        decision=decision, reason=reason, returned_to=None if approve else str(target),
    )  # fmt: skip
    session.add(signoff)
    session.flush()
    _audit(session, scope, actor, "claims.signoff.recorded", "claims_file", file.id,
           decision=str(decision), reason=reason or None,
           return_to=None if approve else str(target))  # fmt: skip
    if not approve and target == FileStatus.ISSUES_SENT:
        # the client must resubmit: the file moves only when the letter that tells them is
        # approved (a draft prefilled with this reason)
        letters.draft_from_rejection(session, scope, actor, file, signoff.id, reason)
        return signoff
    _set_status(session, scope, actor, file, target, reason=reason or None)
    if approve:
        client = _get(session, scope, Client, file.client_id, lock=True)
        if client.status != CS.LIVE:
            client.status = CS.LIVE
            session.flush()
            _audit(session, scope, actor, "claims.client.live", "claims_client", client.id,
                   file_id=file.id)  # fmt: skip
        from claims_onboarding.recurring import service as recurring  # noqa: PLC0415 - cycle

        recurring.on_signoff_approved(session, scope, actor, file)  # v1, or a re-onboarding's next
    return signoff


# ---------------------------------------------------------------- automatic status moves
#
# A visitor (or analyst) shouldn't have to press a button to say "now it is masked", "now it is
# under review" or "now it is ready for sign-off": each is a fact the data already shows. They
# are moved by the non-login ``system:workflow`` user, through ``transition`` (so the same guards
# and audit row), with a reason that says they were automatic. Nothing here touches the letter,
# sign-off or accept edges, and four-eyes is unaffected: the system user approves no mapping.


def workflow_user(session: Session, tenant_id: uuid.UUID) -> User:
    """The ``system:workflow`` account (it can never sign in), created if missing."""
    user = session.scalar(select(User).where(User.tenant_id == tenant_id,
                                             User.username == WORKFLOW_USERNAME))  # fmt: skip
    if user is None:
        user = User(id=uuid.uuid4(), tenant_id=tenant_id, username=WORKFLOW_USERNAME,
                    email="system-workflow@example.invalid",
                    password_hash=UNUSABLE_PASSWORD_HASH,
                    role=Role.ANALYST, is_active=False)  # fmt: skip
        session.add(user)
        session.flush()
    return user


def _advance(session: Session, scope: TenantScope, file: ClaimsFile, target: FileStatus,
             reason: str) -> None:  # fmt: skip
    transition(session, scope, workflow_user(session, scope.tenant_id), file.id, target,
               reason=f"automatic: {reason}")  # fmt: skip


def auto_mask(session: Session, scope: TenantScope, file: ClaimsFile) -> bool:
    """``received -> masked`` once the privacy report exists (intake makes it)."""
    if file.status != FileStatus.RECEIVED:
        return False
    _advance(session, scope, file, FileStatus.MASKED, "the privacy report exists")
    return True


def columns_all_decided(session: Session, scope: TenantScope, file_id: uuid.UUID) -> bool:
    """Every column has a decision: an approved mapping (a target, or "unmapped"), or only
    rejected ones (an explicit no). A column with a suggestion still waiting, or with no
    mapping at all (an abstention), is undecided."""
    from claims_onboarding.models import RecurringCheck  # noqa: PLC0415

    columns = list(session.scalars(scope.apply(select(FileColumn), FileColumn)
                                   .where(FileColumn.file_id == file_id)))  # fmt: skip
    if not columns:
        return False
    states: dict[uuid.UUID, set[str]] = {c.id: set() for c in columns}
    for mapping in session.scalars(scope.apply(select(ColumnMapping), ColumnMapping)
                                   .where(ColumnMapping.file_id == file_id)):  # fmt: skip
        states[mapping.file_column_id].add(str(mapping.status))
    check = session.scalar(scope.apply(select(RecurringCheck), RecurringCheck)
                           .where(RecurringCheck.file_id == file_id))  # fmt: skip
    if check is not None:
        # a recurring file: only its changed columns need a decision; an unchanged column the
        # approved mapping left unmapped has nothing to settle
        from claims_onboarding.recurring.service import changed_positions  # noqa: PLC0415

        changed = set(changed_positions(check))
        states = {c.id: states[c.id] for c in columns
                  if states[c.id] or c.position in changed}  # fmt: skip
        if not states:
            return False
    return all(st and (MappingStatus.APPROVED in st or st == {str(MappingStatus.REJECTED)})
               for st in states.values())  # fmt: skip


def auto_review(session: Session, scope: TenantScope, file: ClaimsFile) -> bool:
    """``masked``/``mapped -> under_review`` once every column has a decision."""
    if file.status not in (FileStatus.MASKED, FileStatus.MAPPED):
        return False
    if not columns_all_decided(session, scope, file.id):
        return False
    if file.status == FileStatus.MASKED:
        _advance(session, scope, file, FileStatus.MAPPED, "every column has a decision")
    _advance(session, scope, file, FileStatus.UNDER_REVIEW, "every column has a decision")
    return True


def auto_ready(session: Session, scope: TenantScope, file: ClaimsFile, *, blockers: int) -> bool:
    """``rules_run -> ready_for_signoff`` when no blocker rule failed. Not for a recurring file:
    its way on is the recurring accept path (auto-accept, or a manager accepts)."""
    from claims_onboarding.models import RecurringCheck  # noqa: PLC0415

    if file.status != FileStatus.RULES_RUN or blockers:
        return False
    if session.scalar(scope.apply(select(RecurringCheck.id), RecurringCheck)
                      .where(RecurringCheck.file_id == file.id)) is not None:  # fmt: skip
        return False
    try:
        _advance(session, scope, file, FileStatus.READY_FOR_SIGNOFF, "no blocker rule failed")
    except GuardFailed:  # e.g. no rule produced a result: leave it for a person to look at
        return False
    return True
