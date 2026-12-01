"""Issue letters (Phase 7a; ADR 0017): content, no personal information in any of the 13
clients' letters, escaping, approval rules, the PII gate on edits, versions and roles."""

from __future__ import annotations

import io
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from ai_platform_auth import Conflict, PermissionDenied
from ai_platform_auth.models import AuditLog
from claims_onboarding import service
from claims_onboarding.app import create_app
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.letters import build
from claims_onboarding.letters import service as letters
from claims_onboarding.letters import template as T
from claims_onboarding.models import (
    FileStatus,
    IssueLetterRevision,
    LetterStatus,
    RuleKind,
    RuleResult,
    Severity,
)
from claims_onboarding.status import InvalidTransition
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, PASSWORD, Org
from .letter_helpers import at_rules_run, original_pii_values, week1_entries
from .test_service import _client, _file, _to_rules_run

ENTRIES = week1_entries()


def pdf_text(data: bytes) -> str:
    return "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(data)).pages)


def blocker_file(session: Session, org: Org, *, header: str = "CLM_NBR",
                 code: str = "HP-NORTH") -> Any:  # noqa: ANN401  # fmt: skip
    """A file at rules_run with one failing blocker on ``claim_id`` (a small, values-free
    stand-in for a real run)."""
    headers = [header, "MBR_ID", "SVC_DT", "BILLED_AMT"]
    file = _file(session, org, _client(session, org, code), headers=headers)
    _to_rules_run(session, org, file, approver=org.analyst)
    rule = service.add_rule_definition(
        session, org.scope, org.analyst, rule_key="claim_required", target_field="claim_id",
        rule_text="required", severity=Severity.BLOCKER, kind=RuleKind.BUILT_IN,
    )  # fmt: skip
    rule.rule_type = "required"  # (the engine sets this on real rules)
    service.record_rule_result(session, org.scope, org.analyst, file.id,
                               rule_definition_id=rule.id, failed_rows=7,
                               examples=[{"row": r} for r in (3, 9, 12, 20, 31)])  # fmt: skip
    return file


# ---------------------------------------------------------------- content


def test_the_letter_has_the_facts_a_client_needs(session: Session, org_a: Org) -> None:
    file = blocker_file(session, org_a)
    letter = letters.draft(session, org_a.scope, org_a.analyst, file.id)
    (issue,) = letter.content["issues"]
    assert (issue["rule"], issue["severity"], issue["column"]) == (
        "claim_id: required", "blocker", "CLM_NBR")  # fmt: skip
    assert issue["failed_rows"] == 7 and issue["example_rows"] == [3, 9, 12]  # three at most
    assert "fill this in" in issue["fix"]
    assert letter.template_version == "1" and letter.status == LetterStatus.DRAFT
    assert "1 kind of problem that must be fixed" in letter.content["summary"]
    text = letter.body
    assert "claim_id: required [Must fix]" in text and "rows 3, 9, 12" in text


def test_a_letter_needs_a_blocker_and_rules_run_and_is_one_per_file(
    session: Session, org_a: Org
) -> None:
    clean = _file(session, org_a, _client(session, org_a, "A"))
    with pytest.raises(Conflict, match="at rules_run"):
        letters.draft(session, org_a.scope, org_a.analyst, clean.id)
    _to_rules_run(session, org_a, clean, approver=org_a.analyst)
    with pytest.raises(Conflict, match="no blocker rule failed"):
        letters.draft(session, org_a.scope, org_a.analyst, clean.id)
    file = blocker_file(session, org_a, code="B")
    letters.draft(session, org_a.scope, org_a.analyst, file.id)
    with pytest.raises(Conflict, match="already has an issue letter"):
        letters.draft(session, org_a.scope, org_a.analyst, file.id)


@pytest.mark.parametrize(
    ("root", "entry"), ENTRIES, ids=[f"client{e['client']}" for _, e in ENTRIES]
)
def test_no_original_personal_information_in_any_letter(
    session: Session,
    org_a: Org,
    ingestion: Ingestion,
    root: Any,
    entry: dict[str, Any],  # noqa: ANN401
) -> None:
    file = at_rules_run(session, org_a, ingestion, root, entry, code=f"C{entry['client']}")
    content = build.build_content(session, org_a.scope, file.id, source="rules")
    text, html = build.to_text(content), build.to_html(content)
    pdf = pdf_text(build.to_pdf(content))
    secrets = original_pii_values(root, entry)
    assert secrets  # the file really has personal-information columns
    for value in secrets:
        assert value not in text and value not in html and value not in pdf, value
    assert letters.letter_findings(content) == []  # and the detector agrees: nothing to block
    # the letter, with an issue per failing rule, can be drafted and approved end to end
    if any(i["severity"] == Severity.BLOCKER for i in content["issues"]):
        letter = letters.draft(session, org_a.scope, org_a.analyst, file.id)
        assert letters.approve(session, org_a.scope, org_a.manager, file.id).pdf
        assert file.status == FileStatus.ISSUES_SENT and letter.status == LetterStatus.APPROVED


# ---------------------------------------------------------------- escaping


XSS = "<script>alert(1)</script>"


def test_client_headings_and_analyst_edits_are_escaped(session: Session, org_a: Org) -> None:
    file = blocker_file(session, org_a, header=XSS)
    letters.draft(session, org_a.scope, org_a.analyst, file.id)
    letters.edit(session, org_a.scope, org_a.analyst, file.id,
                 summary="Please see <img src=x onerror=alert(1)> & fix \"quoted\" things.",
                 fixes={"claim_required": "Use <b>bold</b> claim numbers."})  # fmt: skip
    letter = letters.approve(session, org_a.scope, org_a.manager, file.id)
    html = letter.html or ""
    assert "<script" not in html and "<img" not in html and "<b>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html and "&lt;img src=x" in html
    assert (
        "&amp; fix &quot;quoted&quot;" in html or "&amp; fix &#x27;" in html or "&amp; fix" in html
    )
    assert "<script>alert(1)</script>" in pdf_text(bytes(letter.pdf or b""))  # shown as text
    assert "<script>" in letter.body  # the plain-text copy keeps the characters, never markup


# ---------------------------------------------------------------- approval


def test_a_manager_approves_and_only_then_the_file_moves(session: Session, org_a: Org) -> None:
    file = blocker_file(session, org_a)
    with pytest.raises(InvalidTransition, match="issue letter"):
        service.transition(session, org_a.scope, org_a.analyst, file.id, FileStatus.ISSUES_SENT)
    letters.draft(session, org_a.scope, org_a.analyst, file.id)
    assert file.status == FileStatus.RULES_RUN  # drafting moves nothing
    with pytest.raises(PermissionDenied, match="only a manager"):
        letters.approve(session, org_a.scope, org_a.analyst2, file.id)
    assert file.status == FileStatus.RULES_RUN
    letter = letters.approve(session, org_a.scope, org_a.manager, file.id)
    assert file.status == FileStatus.ISSUES_SENT and letter.status == LetterStatus.APPROVED
    assert letter.approved_by == org_a.manager.id and letter.approved_at is not None
    assert letter.html and letter.html.startswith("<!doctype html>")
    assert bytes(letter.pdf or b"").startswith(b"%PDF")
    actions = list(
        session.scalars(
            select(AuditLog.action)
            .where(AuditLog.tenant_id == org_a.tenant.id, AuditLog.action.like("claims.letter.%"))
            .order_by(AuditLog.id)  # (without an order the rows can come back either way round)
        )
    )
    assert actions == ["claims.letter.drafted", "claims.letter.approved"]
    with pytest.raises(Conflict, match="already approved"):
        letters.approve(session, org_a.scope, org_a.manager, file.id)
    with pytest.raises(Conflict, match="can't be changed"):
        letters.edit(session, org_a.scope, org_a.analyst, file.id, closing="Too late.")


def test_nobody_who_wrote_any_revision_can_approve(session: Session, org_a: Org) -> None:
    file = blocker_file(session, org_a)
    letters.draft(session, org_a.scope, org_a.manager, file.id)  # a manager drafts it
    with pytest.raises(PermissionDenied, match="you wrote part of this letter"):
        letters.approve(session, org_a.scope, org_a.manager, file.id)
    letters.edit(session, org_a.scope, org_a.manager2, file.id, closing="Thank you for your help.")
    for author in (org_a.manager, org_a.manager2):  # editing any revision disqualifies
        with pytest.raises(PermissionDenied, match="you wrote part"):
            letters.approve(session, org_a.scope, author, file.id)
    assert file.status == FileStatus.RULES_RUN
    revisions = letters.revisions(session, org_a.scope, letters.get_letter(
        session, org_a.scope, file.id).id)  # fmt: skip
    assert [(r.revision, r.edited_by) for r in revisions] == [
        (1, org_a.manager.id), (2, org_a.manager2.id)]  # fmt: skip
    # a manager who wrote nothing can approve (here: a second org's would be another tenant)
    third = org_a.analyst  # not a manager: still refused, by role
    with pytest.raises(PermissionDenied, match="only a manager"):
        letters.approve(session, org_a.scope, third, file.id)


def test_edits_are_versioned_audited_and_limited(session: Session, org_a: Org) -> None:
    file = blocker_file(session, org_a)
    letter = letters.draft(session, org_a.scope, org_a.analyst, file.id)
    original = letter.content["issues"][0]["fix"]
    letters.edit(
        session,
        org_a.scope,
        org_a.analyst2,
        file.id,
        summary="Hello. Here is what we found.",
        fixes={"claim_required": "Add them."},
    )
    assert letter.revision == 2 and letter.content["summary"] == "Hello. Here is what we found."
    first = session.scalars(
        select(IssueLetterRevision).where(
            IssueLetterRevision.letter_id == letter.id, IssueLetterRevision.revision == 1
        )
    ).one()
    assert first.content["issues"][0]["fix"] == original  # the earlier wording is kept
    facts_before = {k: letter.content["issues"][0][k] for k in ("failed_rows", "example_rows")}
    assert facts_before == {"failed_rows": 7, "example_rows": [3, 9, 12]}
    edited = session.scalars(
        select(AuditLog).where(
            AuditLog.action == "claims.letter.edited", AuditLog.tenant_id == org_a.tenant.id
        )
    ).one()
    assert edited.details["fields"] == ["summary", "fix:claim_required"]
    assert "Add them" not in str(edited.details)  # the audit names fields, not wording
    bad_edits: list[tuple[dict[str, Any], str]] = [
        ({"fixes": {"nope": "x"}}, "no issue with key"),
        ({"summary": "   "}, "can't be empty"),
        ({"closing": "x" * 2001}, "longer than"),
        ({"closing": "bad\x00text"}, "control characters"),
        ({"summary": "Hello. Here is what we found."}, "nothing to change"),
    ]
    for bad, match in bad_edits:
        with pytest.raises(Conflict, match=match):
            letters.edit(session, org_a.scope, org_a.analyst, file.id, **bad)


def test_personal_information_in_an_edit_blocks_approval(session: Session, org_a: Org) -> None:
    file = blocker_file(session, org_a)
    letters.draft(session, org_a.scope, org_a.analyst, file.id)
    letters.edit(session, org_a.scope, org_a.analyst, file.id,
                 summary="Please call Maria Gonzalez on 415-555-0199 or write to "
                         "maria.gonzalez@gmail.com about SSN 123-45-6789.")  # fmt: skip
    with pytest.raises(letters.PiiFound) as info:
        letters.approve(session, org_a.scope, org_a.manager, file.id)
    assert {"PERSON", "EMAIL", "PHONE"} <= set(info.value.kinds)
    assert "Maria" not in str(info.value) and "555" not in str(info.value)  # names kinds only
    assert file.status == FileStatus.RULES_RUN
    blocked = session.scalars(
        select(AuditLog).where(
            AuditLog.action == "claims.letter.blocked", AuditLog.tenant_id == org_a.tenant.id
        )
    ).one()
    assert "Maria" not in str(blocked.details) and blocked.details["kinds"]
    # once the analyst removes it, the same manager can approve
    letters.edit(
        session, org_a.scope, org_a.analyst, file.id, summary="Please fix the items below."
    )
    letters.approve(session, org_a.scope, org_a.manager, file.id)
    assert file.status == FileStatus.ISSUES_SENT


def test_a_letter_drafted_from_old_results_is_refused(session: Session, org_a: Org) -> None:
    file = blocker_file(session, org_a)
    letters.draft(session, org_a.scope, org_a.analyst, file.id)
    result = session.scalars(select(RuleResult).where(RuleResult.file_id == file.id)).one()
    result.failed_rows = 9  # the rules were run again and found more
    session.flush()
    with pytest.raises(Conflict, match="rule results changed"):
        letters.approve(session, org_a.scope, org_a.manager, file.id)


def test_a_rejected_signoff_drafts_a_letter_with_the_reason(session: Session, org_a: Org) -> None:
    file = blocker_file(session, org_a, code="R")
    result = session.scalars(select(RuleResult).where(RuleResult.file_id == file.id)).one()
    result.failed_rows = 0  # the file passes: the manager still found a problem
    session.flush()
    service.transition(session, org_a.scope, org_a.analyst, file.id, FileStatus.READY_FOR_SIGNOFF)
    service.sign_off(
        session,
        org_a.scope,
        org_a.manager,
        file.id,
        approve=False,
        reason="Paid amounts look shifted by one column",
        return_to=FileStatus.ISSUES_SENT,
    )
    letter = letters.get_letter(session, org_a.scope, file.id)
    assert letter.source == "signoff_rejection" and letter.signoff_id is not None
    assert "Paid amounts look shifted" in letter.content["summary"]
    assert file.status == FileStatus.READY_FOR_SIGNOFF
    with pytest.raises(Conflict, match="waiting for approval"):  # no second decision meanwhile
        service.sign_off(session, org_a.scope, org_a.manager2, file.id, approve=True)
    assert letters.get_letter(session, org_a.scope, file.id).created_by is None  # the system's
    letters.approve(
        session, org_a.scope, org_a.manager, file.id
    )  # the rejecting manager wrote no revision
    assert file.status == FileStatus.ISSUES_SENT


# ---------------------------------------------------------------- HTTP


@pytest.fixture
def http(
    ingestion: Ingestion,
    session_factory: sessionmaker[Session],
    session: Session,
    org_a: Org,
    org_b: Org,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    session.commit()
    with TestClient(create_app(session_factory, ingestion=ingestion)) as c:
        yield c


def login(c: TestClient, org: Org, user: Any) -> dict[str, str]:  # noqa: ANN401
    r = c.post("/auth/login", data={"username": f"{org.tenant.slug}/{user.username}",
                                    "password": PASSWORD})  # fmt: skip
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_letter_endpoints_roles_downloads_and_tenants(
    http: TestClient, session: Session, org_a: Org, org_b: Org
) -> None:
    file = blocker_file(session, org_a, header=XSS)
    session.commit()
    fid = file.id
    analyst, viewer = login(http, org_a, org_a.analyst), login(http, org_a, org_a.viewer)
    manager, other = login(http, org_a, org_a.manager), login(http, org_b, org_b.manager)
    url = f"/files/{fid}/letter"
    assert http.post(url, headers=viewer).status_code == 403
    assert http.get(url, headers=analyst).status_code == 404  # nothing drafted yet
    made = http.post(url, headers=analyst)
    assert made.status_code == 201 and made.json()["status"] == "draft"
    assert made.json()["editors"] == [org_a.analyst.username]
    assert http.get(url, headers=viewer).status_code == 200  # read-only
    assert http.patch(url, headers=viewer, json={"closing": "x"}).status_code == 403
    edited = http.patch(url, headers=analyst, json={"closing": "Many thanks."})
    assert edited.status_code == 200 and edited.json()["revision"] == 2
    assert http.patch(url, headers=analyst, json={"bogus": 1}).status_code == 422
    # a draft previews; an analyst can't approve; another tenant sees nothing at all
    assert http.get(f"{url}.html", headers=viewer).status_code == 200
    assert http.post(f"{url}/approve", headers=analyst).status_code == 403
    for method, path in [
        ("get", url),
        ("get", f"{url}.html"),
        ("get", f"{url}.pdf"),
        ("post", f"{url}/approve"),
        ("post", url),
        ("get", f"/files/{fid}/comparison"),
    ]:
        assert getattr(http, method)(path, headers=other).status_code == 404, path
    approved = http.post(f"{url}/approve", headers=manager)
    assert approved.status_code == 200 and approved.json()["approved_by"] == org_a.manager.username
    assert http.get(f"/files/{fid}", headers=analyst).json()["status"] == "issues_sent"
    html = http.get(f"{url}.html", headers=viewer)
    assert html.status_code == 200 and "<script>" not in html.text and "&lt;script&gt;" in html.text
    assert html.headers["content-security-policy"].startswith("default-src 'none'")
    assert html.headers["x-content-type-options"] == "nosniff"
    assert "attachment" in html.headers["content-disposition"]
    pdf = http.get(f"{url}.pdf", headers=viewer)
    assert pdf.content.startswith(b"%PDF") and pdf.headers["content-type"] == "application/pdf"
    assert uuid.UUID(str(fid))  # (the id is a plain UUID in every URL above)


# ---------------------------------------------------------------- the date gate (ADR 0022)


@pytest.mark.parametrize("text", [
    "Please send the corrected file by Friday.",
    "We need the file next week.",
    "Please resend within 5 business days.",
    "Send it by the end of the month, or in two weeks.",
    "The deadline is tomorrow morning.",
    "Files received in March were fine.",
])  # fmt: skip
def test_weekdays_months_and_relative_deadlines_are_not_personal_data(text: str) -> None:
    from claims_onboarding.letters.service import pii_findings

    assert "DATE_TIME" not in pii_findings(text)


@pytest.mark.parametrize("text", [
    "Please send the corrected file by 3/4/2026.",
    "The claim was paid on March 3, 2026.",
    "The service date was 2026-05-17.",
    "The member was born on 12 May 1980.",
])  # fmt: skip
def test_explicit_dates_are_still_blocked(text: str) -> None:
    from claims_onboarding.letters.service import pii_findings

    assert "DATE_TIME" in pii_findings(text) or "DATE_OF_BIRTH" in pii_findings(text)


def test_other_personal_data_is_still_blocked_next_to_a_deadline() -> None:
    from claims_onboarding.letters.service import pii_findings

    found = pii_findings("Email jane.doe@example.com the corrected file by Friday.")
    assert "EMAIL" in found and "DATE_TIME" not in found


@pytest.mark.parametrize("phrase,ok", [
    ("Friday", True), ("next Friday", True), ("March", True), ("end of the month", True),
    ("5 business days", True), ("March 3", False), ("3rd", False), ("2026", False),
    ("12/05/2026", False), ("Friday 12 June", False),
])  # fmt: skip
def test_the_time_phrase_allowlist(phrase: str, ok: bool) -> None:
    from claims_onboarding.letters.service import benign_time_phrase

    assert benign_time_phrase(phrase) is ok


# ------------------------------------------------ fixed template wording vs edits and data (QA-04)


def _both_models(monkeypatch: pytest.MonkeyPatch, model: str) -> None:
    """Run a check against the full (lg) or light (sm) spaCy model."""
    pytest.importorskip("spacy")
    import spacy.util

    if not spacy.util.is_package(model):
        pytest.skip(f"{model} is not installed")
    monkeypatch.setenv("GUARDRAILS_SPACY_MODEL", model)


MODELS = ["en_core_web_lg", "en_core_web_sm"]


def _content(code: str, *, source: str = "rules", reason: str | None = None) -> dict[str, Any]:
    issues = [{"rule": "claim_id: required", "column": "Claim Id", "severity": "blocker",
               "failed_rows": 3, "example_rows": [2], "key": "r1",
               "fix": T.fix_for("required", found=True)}]  # fmt: skip
    return {
        "template_version": T.TEMPLATE_VERSION, "source": source, "client_code": code,
        "file_sequence": 1, "rows": 500, "issues": issues, "closing": T.CLOSING,
        "summary": T.summary_for(source=source, client_code=code, sequence=1, rows=500,
                                 issues=1, blockers=1, reason=reason),
    }  # fmt: skip


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("code", ["C3", "C7", "LSM", "BWB", "HHP"])
def test_clean_template_letters_are_never_flagged_on_either_profile(
    monkeypatch: pytest.MonkeyPatch, model: str, code: str
) -> None:
    """Client codes like C3 and C7 read as people to the small model inside the template's
    own sentence; the verified fixed wording is not scanned for names."""
    _both_models(monkeypatch, model)
    assert letters.letter_findings(_content(code)) == []


@pytest.mark.parametrize("model", MODELS)
def test_names_in_analyst_edits_and_reviewer_notes_are_still_flagged(
    monkeypatch: pytest.MonkeyPatch, model: str
) -> None:
    _both_models(monkeypatch, model)
    edited = _content("C3")
    edited["summary"] += " Please ask Maria Gonzalez at the plan."
    assert "PERSON" in letters.letter_findings(edited)  # an analyst edit
    fix = _content("C3")
    fix["issues"][0]["fix"] = "Please fill this in; Maria Gonzalez knows the file."
    assert "PERSON" in letters.letter_findings(fix)  # an edited "how to fix"
    note = _content("C7", source="signoff_rejection", reason="Maria Gonzalez said the NPIs differ")
    assert "PERSON" in letters.letter_findings(note)  # a reviewer's note inside fixed wording
    closing = _content("C3")
    closing["closing"] += " Ask Maria Gonzalez."
    assert "PERSON" in letters.letter_findings(closing)


def test_a_fixed_template_is_recognised_exactly() -> None:
    assert T.summary_note(_content("C3")) == ""
    rejected = _content("C7", source="signoff_rejection", reason="NPIs look wrong")
    assert T.summary_note(rejected) == "NPIs look wrong"
    changed = _content("C3")
    changed["summary"] = changed["summary"].replace("must be fixed", "should be fixed")
    assert T.summary_note(changed) is None  # an edit: scanned in full
    assert T.summary_note(_content("C3", source="signoff_rejection")) == ""
