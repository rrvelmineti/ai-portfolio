"""Build onboarding states for the assistant tests, and script a model."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from ai_platform_gateway.testing import FakeProvider, completion, fake_gateway
from claims_onboarding import service
from claims_onboarding.letters import service as letters
from claims_onboarding.models import (
    ClaimsFile,
    FileSource,
    FileStatus,
    Intake,
    IntakeStatus,
    RuleKind,
    Severity,
)
from sqlalchemy.orm import Session

from .conftest import Org
from .test_letters import blocker_file
from .test_service import _client, _file, _move, _sha, _to_rules_run

ALIAS = "groq-oss"  # the fake provider below is registered as "groq"


def file_at(session: Session, org: Org, status: FileStatus, code: str = "HP-NORTH") -> ClaimsFile:
    """A fresh client with one file brought to ``status`` by the real service calls."""
    client = _client(session, org, code)
    file = _file(session, org, client, sha256=_sha(code))
    if status == FileStatus.RECEIVED:
        return file
    if status == FileStatus.MASKED:
        _move(session, org, file, FileStatus.MASKED)
    elif status == FileStatus.MAPPED:
        _move(session, org, file, FileStatus.MASKED, FileStatus.MAPPED)
    else:
        _to_rules_run(
            session, org, file, approver=org.analyst
        )  # masked, mapped, approved, rules_run
        if status == FileStatus.UNDER_REVIEW:
            raise ValueError("build UNDER_REVIEW with under_review_file()")
    return file


def under_review_file(session: Session, org: Org, code: str = "HP-NORTH") -> ClaimsFile:
    file = _file(session, org, _client(session, org, code), sha256=_sha(code))
    _move(session, org, file, FileStatus.MASKED, FileStatus.MAPPED)
    from .test_service import _approve_all  # noqa: PLC0415

    _approve_all(session, org, file, org.analyst)
    _move(session, org, file, FileStatus.UNDER_REVIEW)
    return file


def failing_rule(
    session: Session,
    org: Org,
    file: ClaimsFile,
    *,
    key: str = "claim_required",
    field: str = "claim_id",
    text: str = "required",
    failed: int = 7,
    severity: Severity = Severity.BLOCKER,
    examples: Any = None,
) -> None:  # noqa: ANN401
    rule = service.add_rule_definition(
        session, org.scope, org.analyst, rule_key=key, target_field=field, rule_text=text,
        severity=severity, kind=RuleKind.BUILT_IN)  # fmt: skip
    rule.rule_type = "required"
    service.record_rule_result(session, org.scope, org.analyst, file.id,
                               rule_definition_id=rule.id, failed_rows=failed,
                               examples=examples or [{"row": 3}])  # fmt: skip


def at_issues_sent(session: Session, org: Org, code: str = "HP-NORTH",
                   extra: list[dict[str, Any]] | None = None) -> ClaimsFile:  # fmt: skip
    """A file at issues_sent: one failing blocker rule (claim_required, 7 rows) plus any
    ``extra`` rules (kwargs for ``failing_rule``), recorded while the file is at rules_run."""
    file = blocker_file(session, org, code=code)
    for kwargs in extra or []:
        failing_rule(session, org, file, **kwargs)
    letters.draft(session, org.scope, org.analyst, file.id)
    letters.approve(session, org.scope, org.manager, file.id)
    return file  # type: ignore[no-any-return]


def at_ready(session: Session, org: Org, code: str = "HP-NORTH") -> ClaimsFile:
    file = file_at(session, org, FileStatus.RULES_RUN, code)
    failing_rule(session, org, file, failed=0)  # a rule that passed: the guard wants a result
    service.transition(session, org.scope, org.analyst, file.id, FileStatus.READY_FOR_SIGNOFF)
    return file


def add_source(session: Session, org: Org, client_id: uuid.UUID, *, name: str = "drop",
               error: str | None = "TimeoutError") -> FileSource:  # fmt: skip
    src = FileSource(id=uuid.uuid4(), tenant_id=org.tenant.id, client_id=client_id, kind="sftp",
                     name=name, host="sftp.example.test", path="/in", last_error=error)  # fmt: skip
    session.add(src)
    session.flush()
    return src


def add_rejected_intake(session: Session, org: Org, client_id: uuid.UUID,
                        reason: str = "file is not a text or xlsx file") -> Intake:  # fmt: skip
    row = Intake(id=uuid.uuid4(), tenant_id=org.tenant.id, client_id=client_id, source="upload",
                 filename="bad.bin", size_bytes=10, sha256=_sha(str(uuid.uuid4())),
                 status=IntakeStatus.REJECTED, reasons=[reason], report={},
                 created_at=datetime.now(UTC))  # fmt: skip
    session.add(row)
    session.flush()
    return row


# ---------------------------------------------------------------- a scripted model

Reply = dict[str, Any] | BaseException | Callable[[Any], dict[str, Any]]


def scripted(route: Reply, narrate: Reply) -> tuple[Any, FakeProvider]:
    """A gateway whose model routes with ``route`` and words answers with ``narrate``.

    ``narrate`` may be a function of the fact list it was shown (to cite real ids); ``route``
    may be a function of the question text."""
    provider = FakeProvider("groq", ["unused"])

    def complete(request: Any) -> Any:  # noqa: ANN401
        provider.requests.append(request)
        text = request.messages[-1].text()
        arg: Any
        if "route one question" in (request.system or ""):
            reply: Reply = route
            arg = text.split(")\n", 1)[1].split("\n<<<END", 1)[0]  # the fenced question
        else:
            reply = narrate
            arg = json.loads(text[text.index("[{") : text.rindex("}]") + 2])
        if isinstance(reply, BaseException):
            raise reply
        body = reply(arg) if callable(reply) else reply
        return completion(json.dumps(body), 300, 80)

    provider.complete = complete  # type: ignore[method-assign]
    return fake_gateway({"groq": provider}), provider


def cite_all(shown: list[dict[str, Any]]) -> dict[str, Any]:
    """A faithful narration: the summary cites the last fact, one item per blocking fact."""
    blocking = [f for f in shown if f["blocking"]]
    return {"summary": shown[-1]["text"], "summary_facts": [shown[-1]["id"]],
            "items": [{"text": f["text"], "facts": [f["id"]]} for f in blocking]}  # fmt: skip


def prompts(provider: FakeProvider) -> str:
    """Everything the model was sent (system and user text), for 'never sent' checks."""
    return "\n".join((r.system or "") + "\n" + r.messages[-1].text() for r in provider.requests)
