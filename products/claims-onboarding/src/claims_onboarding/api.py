"""HTTP endpoints for Phase 1: clients, files, status changes, mapping decisions, sign-off.

No ``from __future__ import annotations``: FastAPI needs the real ``Depends`` objects in
the endpoint signatures.

Roles: viewer reads; analyst (and above) writes; only admin (manager) signs off. Every
write commits its audit row with it (``service.py``).
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, Self

from ai_platform_auth import Auth, NotFound, Role, TenantScope, User, audit
from ai_platform_common.config import get_bool
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from claims_onboarding import service, watch
from claims_onboarding import summary as home_summary
from claims_onboarding.ingestion import pipeline
from claims_onboarding.ingestion.crypto import KeyConfigError
from claims_onboarding.ingestion.netguard import SourceHostRefused
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.ingestion.sources import UploadSource
from claims_onboarding.letters import build as letter_build
from claims_onboarding.letters import compare as letter_compare
from claims_onboarding.letters import service as letters
from claims_onboarding.mapping import service as mapping
from claims_onboarding.models import FileSource, FileStatus, Intake, OutboxEvent, RuleKind
from claims_onboarding.notify import events as notify_events
from claims_onboarding.notify import subscriptions as webhooks
from claims_onboarding.notify.delivery import Notifier
from claims_onboarding.privacy import service as privacy
from claims_onboarding.privacy.classify import ALL_TYPES
from claims_onboarding.rules import service as rules
from claims_onboarding.rules.engine import DATE_FORMATS, SEVERITIES, TYPES

# ---------------------------------------------------------------- schemas


class ClientIn(BaseModel):
    code: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=1, max_length=200)
    go_live_target: date | None = None


class ClientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    code: str
    name: str
    status: str
    date_format: str = "YYYY-MM-DD"
    amount_style: str = "plain"
    go_live_target: date | None
    created_at: datetime


class IntakeOut(BaseModel):
    """An upload's intake report: counts, positions and column names, never values."""

    intake_id: uuid.UUID
    status: str  # accepted | rejected
    source: str = "upload"  # upload | sftp | s3
    client_id: uuid.UUID
    file_id: uuid.UUID | None
    created_at: datetime
    report: dict[str, Any]


class OverridesIn(BaseModel):
    """Parse settings to use instead of detection (saved on the client)."""

    model_config = ConfigDict(extra="forbid")
    encoding: Literal["utf-8", "utf-8-sig", "cp1252", "latin-1"] | None = None
    delimiter: Literal[",", "|", "\t"] | None = None
    header_line: int | None = Field(default=None, ge=1)
    footer_lines: Literal[0, 1] | None = None
    sheet: str | None = Field(default=None, max_length=100)


class PrivacyReportOut(BaseModel):
    """Column types, confidence, how each was decided, and masked counts: never values."""

    file_id: uuid.UUID
    created_at: datetime
    updated_at: datetime
    report: dict[str, Any]


class ClassificationsIn(BaseModel):
    """Column header -> corrected type; saved for the client's next files too."""

    model_config = ConfigDict(extra="forbid")
    columns: dict[str, str] = Field(min_length=1, max_length=200)

    def check(self) -> dict[str, str]:
        bad = sorted({t for t in self.columns.values() if t not in ALL_TYPES})
        if bad:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                f"unknown type(s) {bad}; use one of {sorted(ALL_TYPES)}",
            )
        return self.columns


class SuggestIn(BaseModel):
    """Which signals to combine, and which free-tier model (ADR 0013)."""

    model_config = ConfigDict(extra="forbid")
    signals: list[Literal["heuristics", "retrieval", "llm"]] = Field(
        default=["heuristics", "retrieval", "llm"], min_length=1
    )
    alias: Literal["groq-oss", "gemini-35-flash-lite", "gemini-35-flash", "gemini-flash"] = (
        "groq-oss"
    )


class SuggestionRow(BaseModel):
    file_column_id: uuid.UUID
    position: int
    header: str
    decision: str  # suggest | abstain | ambiguous | withheld
    target: str | None
    confidence: float
    candidates: list[tuple[str, float]]
    reason: str
    sources: dict[str, Any]
    carried_from_version: int | None = None  # a recurring file's column carried, not suggested
    mapping: dict[str, Any] | None


class SuggestionsOut(BaseModel):
    file_id: uuid.UUID
    file_status: str
    run: dict[str, Any] | None  # None: nothing was suggested (a recurring file's carried columns)
    columns: list[SuggestionRow]


class DecisionsIn(BaseModel):
    """Approve, reject or edit (choose a target) per column; send many to bulk-approve."""

    model_config = ConfigDict(extra="forbid")
    decisions: list[mapping.Decision] = Field(min_length=1, max_length=500)


class RuleIn(BaseModel):
    """A rule from the builder form: field, type, parameters and severity."""

    model_config = ConfigDict(extra="forbid")
    field: str = Field(min_length=1, max_length=100, pattern=r"^[a-z][a-z0-9_]*$")
    type: Literal[TYPES]  # type: ignore[valid-type]
    params: dict[str, Any] = Field(default_factory=dict)
    severity: Literal[SEVERITIES] = "blocker"  # type: ignore[valid-type]


class DraftIn(RuleIn):
    client_id: uuid.UUID | None = None  # null = every client of the tenant
    rule_key: str | None = Field(default=None, max_length=100)  # set to change an existing rule
    kind: Literal["analyst", "ai"] = "analyst"
    model: str | None = Field(default=None, max_length=200)  # for an accepted AI suggestion


class RuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    rule_key: str
    version: int
    kind: str
    client_id: uuid.UUID | None
    target_field: str
    rule_text: str
    rule_type: str | None
    params: dict[str, Any]
    severity: str
    status: str
    created_by: uuid.UUID | None
    decided_by: uuid.UUID | None
    # with ``GET /rules?file_id=``: what each draft would flag on that file
    flagged: int | None = None
    rows: int | None = None
    suspicious: bool | None = None
    decided_at: datetime | None
    rejected_reason: str | None
    model: str | None
    created_at: datetime


class RuleDecisionIn(BaseModel):
    approve: bool
    reason: str | None = Field(default=None, max_length=1000)


class FormatsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date_format: Literal[tuple(DATE_FORMATS)] | None = None  # type: ignore[valid-type]
    amount_style: Literal["plain", "currency"] | None = None


class SuggestRulesIn(BaseModel):
    alias: Literal["groq-oss", "gemini-35-flash-lite", "gemini-35-flash", "gemini-flash"] = (
        "groq-oss"
    )


class ColumnOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    position: int
    header: str


class MappingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    file_column_id: uuid.UUID
    target_field: str
    status: str
    confidence: Decimal | None
    model: str | None
    approved_by: uuid.UUID | None
    rejected_by: uuid.UUID | None
    decided_at: datetime | None


class FileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    client_id: uuid.UUID
    sequence: int
    previous_file_id: uuid.UUID | None
    filename: str
    sha256: str
    size_bytes: int
    row_count: int | None
    status: str
    status_changed_at: datetime
    created_at: datetime


class FileDetail(FileOut):
    columns: list[ColumnOut]
    mappings: list[MappingOut]
    mapping_approvers: list[str] = []  # usernames; they can't decide this file's sign-off


class TransitionIn(BaseModel):
    to: FileStatus
    reason: str | None = Field(default=None, max_length=service.MAX_REASON)


class MappingIn(BaseModel):
    file_column_id: uuid.UUID
    target_field: str = Field(min_length=1, max_length=100, pattern=r"^[a-z][a-z0-9_]*$")
    confidence: Decimal | None = Field(default=None, ge=0, le=1)
    model: str | None = Field(default=None, max_length=200)


class DecisionIn(BaseModel):
    approve: bool


class SignoffIn(BaseModel):
    """Approve -> live. Reject -> ``reason`` and ``return_to`` are required."""

    approve: bool
    reason: str = Field(default="", max_length=service.MAX_REASON)
    return_to: Literal[FileStatus.UNDER_REVIEW, FileStatus.ISSUES_SENT] | None = None


class SignoffOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    file_id: uuid.UUID
    signed_by: uuid.UUID
    decision: str
    reason: str
    returned_to: str | None
    signed_at: datetime


class CredentialsIn(BaseModel):
    """Write-only: sent when a source is created or its credentials change, never returned."""

    model_config = ConfigDict(extra="forbid")
    password: SecretStr | None = None
    private_key: SecretStr | None = None
    passphrase: SecretStr | None = None
    access_key_id: SecretStr | None = None
    secret_access_key: SecretStr | None = None

    def values(self) -> dict[str, str]:
        return {k: v.get_secret_value() for k, v in self.model_dump().items() if v is not None}


class SourceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["sftp", "s3"]
    name: str = Field(min_length=1, max_length=100)
    path: str = Field(max_length=500, description="SFTP folder, or S3 key prefix")
    file_pattern: str = Field(default="*", max_length=200)
    interval_minutes: int = Field(default=15, ge=1, le=1440)
    enabled: bool = True
    host: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    username: str | None = Field(default=None, max_length=200)
    host_key: str | None = Field(default=None, max_length=2000, description="ssh-keyscan line")
    bucket: str | None = Field(default=None, max_length=63)
    endpoint_url: str | None = Field(default=None, max_length=500)
    region: str | None = Field(default=None, max_length=40)
    credentials: CredentialsIn


class SourcePatch(BaseModel):
    """Only the fields given change. Changing the host, user, endpoint or bucket needs the
    credentials again."""

    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    path: str | None = Field(default=None, max_length=500)
    file_pattern: str | None = Field(default=None, max_length=200)
    interval_minutes: int | None = Field(default=None, ge=1, le=1440)
    enabled: bool | None = None
    host: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    username: str | None = Field(default=None, max_length=200)
    host_key: str | None = Field(default=None, max_length=2000)
    bucket: str | None = Field(default=None, max_length=63)
    endpoint_url: str | None = Field(default=None, max_length=500)
    region: str | None = Field(default=None, max_length=40)
    credentials: CredentialsIn | None = None


class SourceOut(BaseModel):
    """A source as the API shows it: never any credential, only whether one is stored."""

    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    client_id: uuid.UUID
    kind: str
    name: str
    host: str | None
    port: int | None
    username: str | None
    bucket: str | None
    endpoint_url: str | None
    region: str | None
    path: str
    file_pattern: str
    interval_minutes: int
    enabled: bool
    host_key: str | None  # the pinned public key
    has_credentials: bool
    last_polled_at: datetime | None
    last_error: str | None
    created_at: datetime

    @classmethod
    def of(cls, s: FileSource) -> Self:
        base = {k: getattr(s, k) for k in cls.model_fields if k != "has_credentials"}
        return cls(**base, has_credentials=s.credentials_enc is not None)


class ObjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    path: str
    size_bytes: int
    outcome: str  # accepted | rejected | duplicate
    intake_id: uuid.UUID | None
    moved_to: str | None
    note: str | None
    seen_at: datetime


class LetterOut(BaseModel):
    """An issue letter: facts (rule, counts, row numbers) and the wording around them. No
    claim values, ever."""

    id: uuid.UUID
    file_id: uuid.UUID
    status: str  # draft | approved
    source: str  # rules | signoff_rejection
    template_version: str
    revision: int
    content: dict[str, Any]
    editors: list[str] = Field(description="usernames of everyone who wrote a revision")
    approved_by: str | None
    approved_at: datetime | None
    created_at: datetime
    updated_at: datetime


class LetterEdit(BaseModel):
    """Only the wording can change; ``fixes`` is keyed by the issue's ``key``."""

    model_config = ConfigDict(extra="forbid")
    summary: str | None = Field(default=None, max_length=2000)
    closing: str | None = Field(default=None, max_length=2000)
    fixes: dict[str, str] | None = None


class WebhookIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=1000)
    events: list[str] | None = Field(default=None, description="default: every event")


class WebhookPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    events: list[str] | None = None


class WebhookOut(BaseModel):
    """A subscriber as the API shows it: the host, never the URL or the secret."""

    id: uuid.UUID
    name: str
    host: str
    events: list[str]
    enabled: bool
    created_at: datetime


class WebhookCreated(WebhookOut):
    secret: str = Field(description="the signing secret: shown only now")


# ---------------------------------------------------------------- router


def _cap_guest_clients(session: Session, user: User) -> None:
    """On the public demo a guest login may create only a few clients a day (a 429 that says
    when it resets). Everyone else, and a demo with caps off, is not limited."""
    if not get_bool("DEMO_AI_CAPS", False):
        return
    from ai_platform_demo.landing import GUESTS  # noqa: PLC0415
    from ai_platform_demo.usage import UsageCaps, reserve_client  # noqa: PLC0415

    if user.username in {g.username for g in GUESTS}:
        reserve_client(session, user.id, UsageCaps.from_env())


def build_router(auth: Auth, ingestion: Ingestion | None = None,
                 notifier: Notifier | None = None) -> APIRouter:  # fmt: skip
    router = APIRouter(tags=["claims"])
    SessionDep = Annotated[Session, Depends(auth.get_session, scope="function")]  # noqa: N806
    ScopeDep = Annotated[TenantScope, Depends(auth.get_tenant_scope)]  # noqa: N806
    Viewer = Annotated[User, Depends(auth.require_role(Role.VIEWER))]  # noqa: N806
    Analyst = Annotated[User, Depends(auth.require_role(Role.ANALYST))]  # noqa: N806
    Manager = Annotated[User, Depends(auth.require_role(Role.MANAGER))]  # noqa: N806
    Admin = Annotated[User, Depends(auth.require_role(Role.ADMIN))]  # noqa: N806

    def detail(session: Session, scope: TenantScope, file_id: uuid.UUID) -> FileDetail:
        file = service.get_file(session, scope, file_id)
        return FileDetail(
            **FileOut.model_validate(file).model_dump(),
            columns=[ColumnOut.model_validate(c)
                     for c in service.file_columns(session, scope, file.id)],
            mappings=[MappingOut.model_validate(m)
                      for m in service.file_mappings(session, scope, file.id)],
            mapping_approvers=service.mapping_approvers(session, scope, file.id),
        )  # fmt: skip

    @router.post("/clients", response_model=ClientOut, status_code=status.HTTP_201_CREATED)
    def create_client(body: ClientIn, user: Analyst, scope: ScopeDep,
                      session: SessionDep) -> ClientOut:  # fmt: skip
        client = service.create_client(session, scope, user, code=body.code, name=body.name,
                                       go_live_target=body.go_live_target)  # fmt: skip
        _cap_guest_clients(session, user)  # after the create: over the cap rolls it back (429)
        session.commit()
        return ClientOut.model_validate(client)

    @router.get("/clients", response_model=list[ClientOut])
    def list_clients(_user: Viewer, scope: ScopeDep, session: SessionDep) -> list[ClientOut]:
        return [ClientOut.model_validate(c) for c in service.list_clients(session, scope)]

    @router.get("/clients/{client_id}", response_model=ClientOut)
    def get_client(client_id: uuid.UUID, _user: Viewer, scope: ScopeDep,
                   session: SessionDep) -> ClientOut:  # fmt: skip
        return ClientOut.model_validate(service.get_client(session, scope, client_id))

    def need_ingestion() -> Ingestion:
        if ingestion is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                                "file ingestion isn't configured (CLAIMS_FILE_KEYS, "
                                "CLAIMS_HASH_KEYS, CLAIMS_STORAGE)")  # fmt: skip
        return ingestion

    def intake_out(session: Session, scope: TenantScope, intake: Intake) -> IntakeOut:
        return IntakeOut(intake_id=intake.id, status=intake.status, source=intake.source,
                         client_id=intake.client_id,
                         file_id=pipeline.file_id_for_intake(session, scope, intake.id),
                         created_at=intake.created_at, report=intake.report)  # fmt: skip

    @router.post(
        "/clients/{client_id}/files",
        response_model=IntakeOut,
        status_code=status.HTTP_201_CREATED,
        responses={422: {"model": IntakeOut, "description": "rejected at intake"}},
    )
    async def upload_file(
        client_id: uuid.UUID, user: Analyst, scope: ScopeDep, session: SessionDep,
        file: Annotated[UploadFile, File(description="The client's claims extract")],
        previous_file_id: Annotated[uuid.UUID | None, Form()] = None,
    ) -> IntakeOut | JSONResponse:  # fmt: skip
        """Upload a client's file. Safety checks, then parsing; 201 with the intake report,
        or 422 with the reasons (a rejected file is never stored or registered)."""
        ing = need_ingestion()
        data = await file.read(ing.limits.max_bytes + 1)  # one byte over: enough to refuse
        source = UploadSource(file.filename or "", data, user.id)
        result = pipeline.ingest(
            session,
            scope,
            user,
            client_id,
            next(source.fetch()),
            ing,
            previous_file_id=previous_file_id,
            auto_advance=True,
        )
        session.commit()
        out = intake_out(session, scope, result.intake)
        if not result.accepted:
            return JSONResponse(out.model_dump(mode="json"),
                                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT)  # fmt: skip
        return out

    @router.get("/intakes/{intake_id}", response_model=IntakeOut)
    def get_intake(intake_id: uuid.UUID, user: Analyst, scope: ScopeDep,
                   session: SessionDep) -> IntakeOut:  # fmt: skip
        """The intake report of one upload (accepted or rejected)."""
        intake = pipeline.intake_for(session, scope, intake_id)
        audit(session, "claims.intake.viewed", tenant_id=scope.tenant_id, user_id=user.id,
              resource_type="claims_intake", resource_id=str(intake.id))  # fmt: skip
        session.commit()
        return intake_out(session, scope, intake)

    @router.get("/files/{file_id}/intake", response_model=IntakeOut)
    def get_file_intake(file_id: uuid.UUID, user: Analyst, scope: ScopeDep,
                        session: SessionDep) -> IntakeOut:  # fmt: skip
        f = service.get_file(session, scope, file_id)
        if f.intake_id is None:
            raise NotFound("this file was registered without an upload, so it has no intake report")
        return get_intake(f.intake_id, user, scope, session)

    @router.patch("/files/{file_id}/parse-overrides", response_model=IntakeOut)
    def set_parse_overrides(file_id: uuid.UUID, body: OverridesIn, user: Analyst,
                            scope: ScopeDep, session: SessionDep) -> IntakeOut:  # fmt: skip
        """Re-parse a ``received`` file with these settings and keep them for this client's
        next files."""
        intake = pipeline.reparse(
            session, scope, user, file_id, body.model_dump(exclude_unset=True), need_ingestion()
        )
        session.commit()
        return intake_out(session, scope, intake)

    def report_out(r: Any) -> PrivacyReportOut:  # noqa: ANN401 - a PrivacyReport row
        return PrivacyReportOut(file_id=r.file_id, created_at=r.created_at,
                                updated_at=r.updated_at, report=r.report)  # fmt: skip

    @router.get("/files/{file_id}/privacy-report", response_model=PrivacyReportOut)
    def get_privacy_report(file_id: uuid.UUID, user: Analyst, scope: ScopeDep,
                           session: SessionDep) -> PrivacyReportOut:  # fmt: skip
        """How each column was classified and masked (no values)."""
        report = privacy.get_report(session, scope, file_id)
        audit(session, "claims.privacy.report_viewed", tenant_id=scope.tenant_id,
              user_id=user.id, resource_type="claims_file", resource_id=str(file_id))  # fmt: skip
        session.commit()
        return report_out(report)

    @router.patch("/files/{file_id}/pii-classifications", response_model=PrivacyReportOut)
    def correct_classifications(
        file_id: uuid.UUID, body: ClassificationsIn, user: Analyst, scope: ScopeDep,
        session: SessionDep,
    ) -> PrivacyReportOut:  # fmt: skip
        """Correct column types: the file is masked again, and the corrections are kept
        for this client's next files (audited)."""
        ing = need_ingestion()
        report = privacy.correct_classifications(session, scope, user, file_id, body.check(),
                                                 ing.hash_keys, ing.file_keys)  # fmt: skip
        session.commit()
        return report_out(report)

    @router.post("/files/{file_id}/suggestions", response_model=SuggestionsOut,
                 status_code=status.HTTP_201_CREATED)  # fmt: skip
    def suggest_mappings(file_id: uuid.UUID, body: SuggestIn, user: Analyst, scope: ScopeDep,
                         session: SessionDep) -> SuggestionsOut:  # fmt: skip
        """Suggest a target for every column of a masked file (heuristics, retrieval and
        one model call, combined). The file moves to mapped; the analyst decides."""
        mapping.run(session, scope, user, file_id, signals=body.signals, alias=body.alias)
        session.commit()
        return SuggestionsOut.model_validate(mapping.view(session, scope, file_id))

    @router.get("/files/{file_id}/suggestions", response_model=SuggestionsOut)
    def get_suggestions(file_id: uuid.UUID, _user: Viewer, scope: ScopeDep,
                        session: SessionDep) -> SuggestionsOut:  # fmt: skip
        return SuggestionsOut.model_validate(mapping.view(session, scope, file_id))

    @router.post("/files/{file_id}/mapping-decisions", response_model=SuggestionsOut)
    def decide_mappings(file_id: uuid.UUID, body: DecisionsIn, user: Analyst, scope: ScopeDep,
                        session: SessionDep) -> SuggestionsOut:  # fmt: skip
        """Approve, reject or edit mappings (all or nothing). Approvals teach retrieval."""
        mapping.decide(session, scope, user, file_id, body.decisions)
        service.auto_review(session, scope, service.get_file(session, scope, file_id))
        session.commit()
        return SuggestionsOut.model_validate(mapping.view(session, scope, file_id))

    # ---------------------------------------------------------------- rules (Phase 6)

    @router.post("/files/{file_id}/rules/run")
    def run_rules(file_id: uuid.UUID, user: Analyst, scope: ScopeDep,
                  session: SessionDep) -> dict[str, Any]:  # fmt: skip
        """Run every active rule (the file moves to rules_run). With no blocker failure a
        non-recurring file then moves to ready_for_signoff by itself (``moved_to``); with
        one, the issue letter is next (issues_sent when a manager approves it)."""
        summary = rules.run_rules(session, scope, user, file_id, need_ingestion().file_keys)
        file = service.get_file(session, scope, file_id)
        moved = service.auto_ready(session, scope, file, blockers=summary["failing_blockers"])
        summary["moved_to"] = str(FileStatus.READY_FOR_SIGNOFF) if moved else None
        session.commit()
        return summary

    @router.get("/files/{file_id}/rule-results")
    def rule_results(file_id: uuid.UUID, _user: Viewer, scope: ScopeDep,
                     session: SessionDep) -> dict[str, Any]:  # fmt: skip
        """Results by rule and by column (examples are masked)."""
        found = rules.results(session, scope, file_id)
        by_field: dict[str, dict[str, int]] = {}
        for r in found:
            f = by_field.setdefault(r["field"], {"rules": 0, "failed_rows": 0, "blockers": 0})
            f["rules"] += 1
            f["failed_rows"] += r["failed_rows"]
            f["blockers"] += int(r["severity"] == "blocker" and r["failed_rows"] > 0)
        return {"file_id": file_id, "by_rule": found, "by_field": by_field}

    @router.get("/rules", response_model=list[RuleOut])
    def list_rules(_user: Viewer, scope: ScopeDep, session: SessionDep,
                   status_: Annotated[str | None, Query(alias="status")] = None,
                   file_id: uuid.UUID | None = None) -> list[RuleOut]:  # fmt: skip
        """Every rule version. With ``file_id``, each draft also says how many of that
        file's rows it would flag, and whether that's suspicious (more than 20%)."""
        rules.ensure_builtin(session, scope)
        session.commit()
        out = [RuleOut.model_validate(d) for d in rules.list_rules(session, scope, status=status_)]
        if file_id is not None:
            keys = need_ingestion().file_keys
            for r in out:
                if r.status == "draft" and r.rule_type:
                    p = rules.preview(session, scope, file_id, keys, field=r.target_field,
                                      type_=r.rule_type, params=r.params,
                                      severity=r.severity)  # fmt: skip
                    r.flagged, r.rows, r.suspicious = p["flagged"], p["rows"], p["suspicious"]
        return out

    @router.post("/rules", response_model=RuleOut, status_code=status.HTTP_201_CREATED)
    def draft_rule(body: DraftIn, user: Analyst, scope: ScopeDep,
                   session: SessionDep) -> RuleOut:  # fmt: skip
        """A new rule, or the next version of ``rule_key``: a draft until someone else
        approves it."""
        rules.ensure_builtin(session, scope)
        d = rules.draft_rule(session, scope, user, field=body.field, type_=body.type,
                             params=body.params, severity=body.severity,
                             client_id=body.client_id, rule_key_=body.rule_key,
                             kind=RuleKind(body.kind), model=body.model)  # fmt: skip
        session.commit()
        return RuleOut.model_validate(d)

    @router.post("/files/{file_id}/rules/preview")
    def preview_rule(file_id: uuid.UUID, body: RuleIn, _user: Analyst, scope: ScopeDep,
                     session: SessionDep) -> dict[str, Any]:  # fmt: skip
        """What a rule would flag on this file (counts and masked examples); saves nothing."""
        return rules.preview(session, scope, file_id, need_ingestion().file_keys,
                             field=body.field, type_=body.type, params=body.params,
                             severity=body.severity)  # fmt: skip

    @router.post("/rules/{rule_id}/decision", response_model=RuleOut)
    def decide_rule(rule_id: uuid.UUID, body: RuleDecisionIn, user: Analyst, scope: ScopeDep,
                    session: SessionDep) -> RuleOut:  # fmt: skip
        """Approve or reject a draft. Four-eyes: not by the person who wrote it."""
        d = rules.decide_rule(session, scope, user, rule_id, approve=body.approve,
                              reason=body.reason)  # fmt: skip
        session.commit()
        return RuleOut.model_validate(d)

    @router.post("/files/{file_id}/rule-suggestions")
    def suggest_rules(file_id: uuid.UUID, body: SuggestRulesIn, user: Analyst, scope: ScopeDep,
                      session: SessionDep) -> dict[str, Any]:  # fmt: skip
        """Model-proposed rules with how many rows each would flag; nothing is saved."""
        out = rules.suggest_for_file(session, scope, user, file_id, need_ingestion().file_keys,
                                     alias=body.alias)  # fmt: skip
        session.commit()
        return out

    @router.patch("/clients/{client_id}/formats", response_model=ClientOut)
    def set_formats(client_id: uuid.UUID, body: FormatsIn, user: Analyst, scope: ScopeDep,
                    session: SessionDep) -> ClientOut:  # fmt: skip
        """The client's date format and amount style, used by date and number rules."""
        c = rules.set_formats(session, scope, user, client_id, date_format=body.date_format,
                              amount_style=body.amount_style)  # fmt: skip
        session.commit()
        return ClientOut.model_validate(c)

    @router.get("/files", response_model=list[FileOut])
    def list_files(_user: Viewer, scope: ScopeDep, session: SessionDep,
                   client_id: uuid.UUID | None = None) -> list[FileOut]:  # fmt: skip
        """The tenant's files (or one client's), newest first."""
        return [FileOut.model_validate(f)
                for f in service.list_files(session, scope, client_id)]  # fmt: skip

    @router.get("/summary")
    def get_summary(_user: Viewer, scope: ScopeDep, session: SessionDep) -> dict[str, Any]:
        """The home screen's numbers: files processed here, plus the committed results."""
        return home_summary.summary(session, scope)

    @router.get("/files/{file_id}", response_model=FileDetail)
    def get_file(file_id: uuid.UUID, _user: Viewer, scope: ScopeDep,
                 session: SessionDep) -> FileDetail:  # fmt: skip
        return detail(session, scope, file_id)

    @router.post("/files/{file_id}/transitions", response_model=FileOut)
    def move_file(file_id: uuid.UUID, body: TransitionIn, user: Analyst, scope: ScopeDep,
                  session: SessionDep) -> FileOut:  # fmt: skip
        """Change a file's status. Invalid or unguarded changes return 409."""
        file = service.transition(session, scope, user, file_id, body.to, reason=body.reason)
        session.commit()
        return FileOut.model_validate(file)

    @router.post("/files/{file_id}/mappings", response_model=MappingOut,
                 status_code=status.HTTP_201_CREATED)  # fmt: skip
    def suggest_mapping(file_id: uuid.UUID, body: MappingIn, user: Analyst, scope: ScopeDep,
                        session: SessionDep) -> MappingOut:  # fmt: skip
        mapping = service.suggest_mapping(
            session, scope, user, file_id, file_column_id=body.file_column_id,
            target_field=body.target_field, confidence=body.confidence, model=body.model,
        )  # fmt: skip
        session.commit()
        return MappingOut.model_validate(mapping)

    @router.post("/mappings/{mapping_id}/decision", response_model=MappingOut)
    def decide_mapping(mapping_id: uuid.UUID, body: DecisionIn, user: Analyst, scope: ScopeDep,
                       session: SessionDep) -> MappingOut:  # fmt: skip
        mapping = service.decide_mapping(session, scope, user, mapping_id, approve=body.approve)
        service.auto_review(session, scope, service.get_file(session, scope, mapping.file_id))
        session.commit()
        return MappingOut.model_validate(mapping)

    @router.post("/files/{file_id}/signoff", response_model=SignoffOut,
                 status_code=status.HTTP_201_CREATED)  # fmt: skip
    def sign_off(file_id: uuid.UUID, body: SignoffIn, user: Manager, scope: ScopeDep,
                 session: SessionDep) -> SignoffOut:  # fmt: skip
        """Go-live decision (manager only; never the person who approved the mappings).

        Approve: the file goes live. Reject: give a ``reason`` and ``return_to``:
        ``under_review`` (internal fix) or ``issues_sent`` (the client must resubmit).
        """
        signoff = service.sign_off(session, scope, user, file_id, approve=body.approve,
                                   reason=body.reason, return_to=body.return_to)  # fmt: skip
        session.commit()
        return SignoffOut.model_validate(signoff)

    # ---------------------------------------------------------------- watch folders (3b)

    def invalid(exc: Exception) -> HTTPException:
        """422 with a message that never contains a credential value."""
        return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))

    @router.post("/clients/{client_id}/sources", response_model=SourceOut,
                 status_code=status.HTTP_201_CREATED)  # fmt: skip
    def create_source(client_id: uuid.UUID, body: SourceIn, user: Admin, scope: ScopeDep,
                      session: SessionDep) -> SourceOut:  # fmt: skip
        """A watch folder for this client (manager only). The host is resolved and refused if
        it isn't public (unless in ALLOWED_SOURCE_HOSTS); credentials are encrypted and never
        returned."""
        keys = need_ingestion().file_keys
        settings = body.model_dump(exclude={"credentials", "kind"})
        try:
            source = watch.create_source(
                session,
                scope,
                user,
                keys,
                client_id,
                kind=body.kind,
                credentials=body.credentials.values(),
                **settings,
            )
        except (watch.SourceInvalid, SourceHostRefused) as exc:
            raise invalid(exc) from None
        session.commit()
        return SourceOut.of(source)

    @router.get("/clients/{client_id}/sources", response_model=list[SourceOut])
    def list_sources(client_id: uuid.UUID, _user: Analyst, scope: ScopeDep,
                     session: SessionDep) -> list[SourceOut]:  # fmt: skip
        return [SourceOut.of(s) for s in watch.list_sources(session, scope, client_id)]

    @router.patch("/sources/{source_id}", response_model=SourceOut)
    def update_source(source_id: uuid.UUID, body: SourcePatch, user: Admin, scope: ScopeDep,
                      session: SessionDep) -> SourceOut:  # fmt: skip
        keys = need_ingestion().file_keys
        changes = body.model_dump(exclude_unset=True, exclude={"credentials"})
        credentials = body.credentials.values() if body.credentials else None
        try:
            source = watch.update_source(session, scope, user, keys, source_id, changes,
                                         credentials)  # fmt: skip
        except (watch.SourceInvalid, SourceHostRefused) as exc:
            raise invalid(exc) from None
        session.commit()
        return SourceOut.of(source)

    @router.get("/sources/{source_id}/objects", response_model=list[ObjectOut])
    def source_objects(source_id: uuid.UUID, _user: Analyst, scope: ScopeDep,
                       session: SessionDep) -> list[ObjectOut]:  # fmt: skip
        """The most recent files this source pulled, with their outcome."""
        return [
            ObjectOut.model_validate(o) for o in watch.recent_objects(session, scope, source_id)
        ]

    @router.post("/sources/{source_id}/poll")
    def poll_source(source_id: uuid.UUID, user: Analyst, scope: ScopeDep,
                    session: SessionDep) -> dict[str, Any]:  # fmt: skip
        """ "Poll now": pull what's waiting through the normal intake. Counts only; a failure
        is a short ``error`` code (host_key_mismatch, auth_failed, host_refused, ...)."""
        try:
            result = watch.poll_source(session, scope, source_id, need_ingestion(),
                                       trigger="manual", triggered_by=user)  # fmt: skip
        except KeyConfigError as exc:
            raise invalid(exc) from None
        return result.to_json()

    # ---------------------------------------------------------------- issue letters (7a)

    def letter_out(session: Session, scope: TenantScope, letter: Any) -> LetterOut:  # noqa: ANN401
        ids = {r.edited_by for r in letters.revisions(session, scope, letter.id)}
        ids.discard(None)
        if letter.approved_by:
            ids.add(letter.approved_by)
        names = {u.id: u.username for u in session.scalars(
            select(User).where(User.tenant_id == scope.tenant_id, User.id.in_(ids)))}  # fmt: skip
        editors = sorted({names[r.edited_by] for r in letters.revisions(session, scope, letter.id)
                          if r.edited_by in names})  # fmt: skip
        return LetterOut(
            id=letter.id, file_id=letter.file_id, status=letter.status, source=letter.source,
            template_version=letter.template_version, revision=letter.revision,
            content=letter.content, editors=editors,
            approved_by=names.get(letter.approved_by) if letter.approved_by else None,
            approved_at=letter.approved_at, created_at=letter.created_at,
            updated_at=letter.updated_at,
        )  # fmt: skip

    @router.post("/files/{file_id}/letter", response_model=LetterOut,
                 status_code=status.HTTP_201_CREATED)  # fmt: skip
    def draft_letter(file_id: uuid.UUID, user: Analyst, scope: ScopeDep,
                     session: SessionDep) -> LetterOut:  # fmt: skip
        """Draft the issue letter for a file at ``rules_run`` that has failing blockers."""
        letter = letters.draft(session, scope, user, file_id)
        session.commit()
        return letter_out(session, scope, letter)

    @router.get("/files/{file_id}/letter", response_model=LetterOut)
    def read_letter(file_id: uuid.UUID, _user: Viewer, scope: ScopeDep,
                    session: SessionDep) -> LetterOut:  # fmt: skip
        return letter_out(session, scope, letters.get_letter(session, scope, file_id))

    @router.patch("/files/{file_id}/letter", response_model=LetterOut)
    def edit_letter(file_id: uuid.UUID, body: LetterEdit, user: Analyst, scope: ScopeDep,
                    session: SessionDep) -> LetterOut:  # fmt: skip
        """Change the wording of a draft (a new revision, audited)."""
        letter = letters.edit(session, scope, user, file_id, summary=body.summary,
                              closing=body.closing, fixes=body.fixes)  # fmt: skip
        session.commit()
        return letter_out(session, scope, letter)

    @router.post("/files/{file_id}/letter/approve", response_model=LetterOut)
    def approve_letter(file_id: uuid.UUID, user: Manager, scope: ScopeDep,
                       session: SessionDep) -> LetterOut:  # fmt: skip
        """A manager who wrote no revision approves it: frozen as HTML and PDF, and the file
        moves to ``issues_sent``. Blocked if the text contains personal information."""
        try:
            letter = letters.approve(session, scope, user, file_id)
        except letters.PiiFound:
            session.commit()  # keep the audit row of the blocked attempt
            raise
        session.commit()
        return letter_out(session, scope, letter)

    LETTER_HEADERS = {  # noqa: N806 - a constant of this router
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }

    @router.get("/files/{file_id}/letter.html")
    def letter_html(file_id: uuid.UUID, _user: Viewer, scope: ScopeDep,
                    session: SessionDep) -> Response:  # fmt: skip
        """The letter as HTML: the frozen copy once approved, a preview of the draft before."""
        letter = letters.get_letter(session, scope, file_id)
        body = letter.html or letter_build.to_html(letter.content)
        headers = {
            **LETTER_HEADERS,
            "Content-Disposition": 'attachment; filename="issue-letter.html"',
        }
        return Response(body, media_type="text/html; charset=utf-8", headers=headers)

    @router.get("/files/{file_id}/letter.pdf")
    def letter_pdf(file_id: uuid.UUID, _user: Viewer, scope: ScopeDep,
                   session: SessionDep) -> Response:  # fmt: skip
        letter = letters.get_letter(session, scope, file_id)
        body = bytes(letter.pdf) if letter.pdf else letter_build.to_pdf(letter.content)
        headers = {
            **LETTER_HEADERS,
            "Content-Disposition": 'attachment; filename="issue-letter.pdf"',
        }
        return Response(body, media_type="application/pdf", headers=headers)

    @router.get("/files/{file_id}/comparison")
    def read_comparison(file_id: uuid.UUID, _user: Viewer, scope: ScopeDep,
                        session: SessionDep) -> dict[str, Any]:  # fmt: skip
        """A resubmission compared with the file it replaces (404 for a first file)."""
        result = letter_compare.get(session, scope, file_id)
        if result is None:
            raise NotFound("this file has no comparison: it isn't a resubmission, or its "
                           "rules haven't run")  # fmt: skip
        return result

    # ---------------------------------------------------------------- notifications (7a)

    def webhook_out(sub: Any) -> WebhookOut:  # noqa: ANN401
        return WebhookOut(id=sub.id, name=sub.name, host=sub.host, events=list(sub.events),
                          enabled=sub.enabled, created_at=sub.created_at)  # fmt: skip

    @router.post("/webhooks", response_model=WebhookCreated, status_code=status.HTTP_201_CREATED)
    def create_webhook(body: WebhookIn, user: Admin, scope: ScopeDep,
                       session: SessionDep) -> WebhookCreated:  # fmt: skip
        """Subscribe a URL to file events, signed with a secret shown once (manager only)."""
        try:
            sub, secret = webhooks.create(
                session,
                scope,
                user,
                need_ingestion().file_keys,
                name=body.name,
                url=body.url,
                subscribed=body.events,
            )
        except SourceHostRefused as exc:
            raise invalid(exc) from None
        session.commit()
        return WebhookCreated(**webhook_out(sub).model_dump(), secret=secret)

    @router.get("/webhooks", response_model=list[WebhookOut])
    def list_webhooks(_user: Admin, scope: ScopeDep, session: SessionDep) -> list[WebhookOut]:
        return [webhook_out(s) for s in webhooks.listing(session, scope)]

    @router.patch("/webhooks/{sub_id}", response_model=WebhookOut)
    def update_webhook(sub_id: uuid.UUID, body: WebhookPatch, user: Admin, scope: ScopeDep,
                       session: SessionDep) -> WebhookOut:  # fmt: skip
        sub = webhooks.update(session, scope, user, sub_id, enabled=body.enabled,
                              subscribed=body.events)  # fmt: skip
        session.commit()
        return webhook_out(sub)

    @router.post("/webhooks/{sub_id}/test")
    def test_webhook(sub_id: uuid.UUID, user: Admin, scope: ScopeDep,
                     session: SessionDep) -> dict[str, Any]:  # fmt: skip
        """Send a ``ping`` to the subscriber now and say how it went (a code, never a URL)."""
        need_ingestion()
        if notifier is None:  # pragma: no cover - create_app always passes one
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "notifications are off")
        sub = webhooks.get(session, scope, sub_id)
        row_id = notify_events.emit_ping(session, scope, sub)
        session.commit()
        notifier.deliver([row_id])
        with session.begin():
            row = session.get(OutboxEvent, row_id)
            assert row is not None  # noqa: S101
            return {"status": row.status, "error": row.last_error, "http_status": row.last_status}

    return router
