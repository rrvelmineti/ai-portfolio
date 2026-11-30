"""Status moves a person used to press are made by the system, audited (ADR 0022).

Masked when the privacy report exists, under review when every column has a decision, ready for
sign-off when no blocker rule failed. Letter, sign-off and accept gates are untouched."""

from __future__ import annotations

import uuid
from typing import Any

from ai_platform_auth.models import AuditLog, User
from claims_onboarding import service
from claims_onboarding.models import RuleKind, Severity
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from .conftest import Org
from .test_api import _move, _new_file, client, h  # noqa: F401 - the client fixture

__all__ = ["client"]


def _status(c: TestClient, headers: dict[str, str], fid: str) -> str:
    return str(c.get(f"/files/{fid}", headers=headers).json()["status"])


def _map(c: TestClient, headers: dict[str, str], fid: str, column: str, target: str) -> str:
    r = c.post(f"/files/{fid}/mappings", headers=headers,
               json={"file_column_id": column, "target_field": target})  # fmt: skip
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _decide(c: TestClient, headers: dict[str, str], mapping_id: str, approve: bool = True) -> Any:  # noqa: ANN401
    r = c.post(f"/mappings/{mapping_id}/decision", headers=headers, json={"approve": approve})
    assert r.status_code == 200, r.text
    return r


def test_upload_masks_the_file_and_the_system_user_is_the_actor(
    client: TestClient, session: Session, org_a: Org
) -> None:
    analyst = h(client, org_a, org_a.analyst)
    fid = _new_file(client, analyst)["id"]
    assert _status(client, analyst, fid) == "masked"
    rows = session.execute(
        select(AuditLog.details, User.username)
        .join(User, User.id == AuditLog.user_id)
        .where(AuditLog.action == "claims.file.status_changed", AuditLog.resource_id == fid)
    ).all()  # fmt: skip
    assert [(d["to"], u) for d, u in rows] == [("masked", service.WORKFLOW_USERNAME)]
    assert rows[0][0]["reason"].startswith("automatic:")


def test_the_file_goes_to_review_only_when_every_column_has_a_decision(
    client: TestClient, org_a: Org
) -> None:
    analyst = h(client, org_a, org_a.analyst)
    file = _new_file(client, analyst)
    fid, columns = file["id"], [c["id"] for c in file["columns"]]
    first = _map(client, analyst, fid, columns[0], "claim_id")
    second = _map(client, analyst, fid, columns[1], "member_id")
    _decide(client, analyst, first)
    _decide(client, analyst, second)
    assert _status(client, analyst, fid) == "masked"  # the third column has no decision yet
    third = _map(client, analyst, fid, columns[2], "service_date")
    assert _status(client, analyst, fid) == "masked"  # a suggestion waiting is not a decision
    _decide(client, analyst, third, approve=False)  # an explicit no is a decision
    assert _status(client, analyst, fid) == "under_review"


def _under_review(client: TestClient, analyst: dict[str, str], file: dict[str, Any]) -> str:
    fid = file["id"]
    for column, target in zip(file["columns"], ["claim_id", "member_id", "service_date"],
                              strict=True):  # fmt: skip
        _decide(client, analyst, _map(client, analyst, fid, column["id"], target))
    assert _status(client, analyst, fid) == "under_review"
    return str(fid)


def test_a_clean_file_is_ready_for_signoff_by_itself(
    client: TestClient, session: Session, org_a: Org
) -> None:
    """With every blocker rule passing (recorded directly: the default rule library needs a
    fully mapped file), the rules step moves the file on and says so."""
    analyst = h(client, org_a, org_a.analyst)
    fid = _under_review(client, analyst, _new_file(client, analyst))
    _move(client, analyst, fid, "rules_run")
    rule = service.add_rule_definition(
        session, org_a.scope, org_a.analyst, rule_key="claim_id.req", target_field="claim_id",
        rule_text="required", severity=Severity.BLOCKER, kind=RuleKind.BUILT_IN)  # fmt: skip
    service.record_rule_result(session, org_a.scope, org_a.analyst, uuid.UUID(fid),
                               rule_definition_id=rule.id, failed_rows=0)  # fmt: skip
    session.commit()
    file = service.get_file(session, org_a.scope, uuid.UUID(fid))
    assert service.auto_ready(session, org_a.scope, file, blockers=0) is True
    session.commit()
    assert _status(client, analyst, fid) == "ready_for_signoff"
    actor = session.scalar(
        select(User.username).join(AuditLog, AuditLog.user_id == User.id)
        .where(AuditLog.action == "claims.file.status_changed", AuditLog.resource_id == fid,
               AuditLog.details["to"].astext == "ready_for_signoff"))  # fmt: skip
    assert actor == service.WORKFLOW_USERNAME


def test_a_file_with_a_blocker_failure_stays_for_the_letter(
    client: TestClient, session: Session, org_a: Org
) -> None:
    analyst = h(client, org_a, org_a.analyst)
    fid = _under_review(client, analyst, _new_file(client, analyst))
    service.add_rule_definition(session, org_a.scope, org_a.analyst, rule_key="member.ten",
                                target_field="member_id", rule_text="exactly 10 digits",
                                severity=Severity.BLOCKER, kind=RuleKind.BUILT_IN)  # fmt: skip
    session.commit()
    run = client.post(f"/files/{fid}/rules/run", headers=analyst)
    assert run.json()["failing_blockers"] >= 1 and run.json()["moved_to"] is None
    assert _status(client, analyst, fid) == "rules_run"  # a manager's letter moves it on
    refused = client.post(f"/files/{fid}/transitions", headers=analyst,
                          json={"to": "ready_for_signoff"})  # fmt: skip
    assert refused.status_code == 409  # the guard is unchanged
