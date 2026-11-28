"""Rules on Postgres: running on a mapped file, the "required field not mapped" blocker,
reproducible re-runs, masked examples only, the builder with four-eyes and versioning,
AI suggestions, tenant isolation, roles and the HTTP API."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from ai_platform_auth import Conflict, NotFound
from ai_platform_auth.models import AuditLog
from claims_onboarding import service
from claims_onboarding.app import create_app
from claims_onboarding.ingestion import pipeline
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.ingestion.sources import IncomingFile
from claims_onboarding.models import (
    ClaimsFile,
    FileStatus,
    RuleDefinition,
    RuleKind,
    RuleResult,
    RuleStatus,
)
from claims_onboarding.rules import service as rules
from claims_onboarding.synthetic.dictionary import SYNTHETIC_DIR
from claims_onboarding.synthetic.profiles import CLIENTS
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, PASSWORD, Org

MANIFEST = json.loads((SYNTHETIC_DIR / "manifest.json").read_text("utf-8"))
ENTRIES = {(e["client"], e["week"]): e for e in MANIFEST["files"]}


def _key(entry: dict[str, Any], kind: str) -> Any:  # noqa: ANN401 - JSON
    return json.loads((SYNTHETIC_DIR / entry[kind]["path"]).read_text("utf-8"))


def _mapped_file(
    session: Session,
    org: Org,
    ing: Ingestion,
    entry: dict[str, Any],
    *,
    unmap: frozenset[str] = frozenset(),
    code: str | None = None,
) -> ClaimsFile:
    """Ingest a synthetic file, set the client's formats, approve the answer-key mappings
    (minus ``unmap``) and bring the file to under_review."""
    profile = next(c for c in CLIENTS if c.number == entry["client"])
    client = service.create_client(
        session,
        org.scope,
        org.analyst,
        code=code or f"C{entry['client']}W{entry['week']}",
        name="Plan",
    )
    rules.set_formats(
        session,
        org.scope,
        org.analyst,
        client.id,
        date_format=profile.date_format,
        amount_style=profile.amount_style,
    )
    data = (SYNTHETIC_DIR / entry["path"]).read_bytes()
    incoming = IncomingFile(entry["path"].rsplit("/", 1)[1], data, "upload", org.analyst.id)
    file = pipeline.ingest(session, org.scope, org.analyst, client.id, incoming, ing).file
    assert file is not None
    file.created_at = datetime.fromisoformat(entry["as_of"]).replace(tzinfo=UTC)  # received
    service.transition(session, org.scope, org.analyst, file.id, FileStatus.MASKED)
    service.transition(session, org.scope, org.analyst, file.id, FileStatus.MAPPED)
    targets = [c["target"] for c in _key(entry, "mapping_key")["columns"]]
    for column, target in zip(
        service.file_columns(session, org.scope, file.id), targets, strict=True
    ):
        m = service.suggest_mapping(
            session,
            org.scope,
            org.analyst,
            file.id,
            file_column_id=column.id,
            target_field="unmapped" if target in unmap else target,
        )
        service.decide_mapping(session, org.scope, org.analyst2, m.id, approve=True)
    service.transition(session, org.scope, org.analyst, file.id, FileStatus.UNDER_REVIEW)
    return file


def _failed(session: Session, file: ClaimsFile) -> dict[str, int]:
    found = session.execute(
        select(RuleDefinition.rule_key, RuleResult.failed_rows)
        .join(RuleDefinition, RuleDefinition.id == RuleResult.rule_definition_id)
        .where(RuleResult.file_id == file.id)
    ).all()
    return dict(found)


def test_run_matches_the_error_key_and_recommends_the_next_status(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    entry = ENTRIES[(2, 1)]
    file = _mapped_file(session, org_a, ingestion, entry)
    summary = rules.run_rules(session, org_a.scope, org_a.analyst, file.id, ingestion.file_keys)
    assert file.status == FileStatus.RULES_RUN and summary["as_of"].isoformat() == entry["as_of"]
    errors = _key(entry, "error_key")["errors"]
    assert sum(_failed(session, file).values()) == len(errors)
    blockers = any(e["severity"] == "blocker" for e in errors)
    assert summary["recommended_status"] == ("issues_sent" if blockers else "ready_for_signoff")
    if blockers:
        with pytest.raises(service.GuardFailed):
            service.transition(
                session, org_a.scope, org_a.analyst, file.id, FileStatus.READY_FOR_SIGNOFF
            )
    builtins = session.scalars(
        select(RuleDefinition).where(
            RuleDefinition.tenant_id == org_a.tenant.id, RuleDefinition.kind == RuleKind.BUILT_IN
        )
    ).all()
    assert len(builtins) == 32 and all(
        b.status == "active" and b.created_by is None for b in builtins
    )
    assert rules.ensure_builtin(session, org_a.scope) == 0  # idempotent
    actions = set(
        session.scalars(
            select(AuditLog.action).where(
                AuditLog.tenant_id == org_a.tenant.id, AuditLog.action.like("claims.rule%")
            )
        )
    )
    assert {
        "claims.rule.builtin_created",
        "claims.rules.run",
        "claims.rule_result.recorded",
    } <= actions


def test_examples_are_masked_values_only(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    entry = ENTRIES[(2, 1)]
    file = _mapped_file(session, org_a, ingestion, entry)
    rules.run_rules(session, org_a.scope, org_a.analyst, file.id, ingestion.file_keys)
    originals, masked = rules._columns(session, org_a.scope, file, ingestion.file_keys)  # noqa: SLF001
    for r in rules.results(session, org_a.scope, file.id):
        assert len(r["examples"]) == min(r["failed_rows"], rules.MAX_EXAMPLES)
        for ex in r["examples"]:
            for field, value in ex["values"].items():
                assert value == masked[field][ex["row"] - 1]
                if field in ("claim_id", "member_id", "provider_npi", "member_dob"):
                    assert value != originals[field][ex["row"] - 1] or not value.strip()


def test_a_required_field_not_mapped_is_one_blocker(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    file = _mapped_file(
        session, org_a, ingestion, ENTRIES[(3, 1)], unmap=frozenset({"member_id", "paid_date"})
    )
    summary = rules.run_rules(session, org_a.scope, org_a.analyst, file.id, ingestion.file_keys)
    found = {r["rule_key"]: r for r in rules.results(session, org_a.scope, file.id)}
    missing = found["member_id.required"]
    assert missing["note"] == rules.NOT_MAPPED and missing["severity"] == "blocker"
    assert missing["failed_rows"] == file.row_count and missing["examples"] == []
    # optional paid_date: its rules are skipped and listed, not failed
    assert not any(k.startswith("paid_date.") for k in found)
    assert {s["rule"] for s in summary["skipped"]} >= {"paid_date.date", "paid_date.not_future"}
    assert summary["recommended_status"] == "issues_sent"


def test_a_rerun_a_year_later_gives_identical_results(
    session: Session, org_a: Org, ingestion: Ingestion, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = _mapped_file(session, org_a, ingestion, ENTRIES[(4, 1)])
    rules.run_rules(session, org_a.scope, org_a.analyst, file.id, ingestion.file_keys)
    first = {
        r["rule_key"]: (r["failed_rows"], r["as_of"])
        for r in rules.results(session, org_a.scope, file.id)
    }

    class Later(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]  # noqa: ANN401
            return datetime.now(tz) + timedelta(days=365)

    monkeypatch.setattr(rules, "datetime", Later)
    rules.run_rules(session, org_a.scope, org_a.analyst, file.id, ingestion.file_keys)  # re-run
    again = {
        r["rule_key"]: (r["failed_rows"], r["as_of"])
        for r in rules.results(session, org_a.scope, file.id)
    }
    assert again == first and {a for _, a in first.values()} == {rules.received_date(file)}


# ---------------------------------------------------------------- the builder


def test_builder_four_eyes_and_versioning(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    file = _mapped_file(session, org_a, ingestion, ENTRIES[(5, 1)])
    rules.run_rules(session, org_a.scope, org_a.analyst, file.id, ingestion.file_keys)
    old = session.scalar(
        select(RuleDefinition).where(
            RuleDefinition.tenant_id == org_a.tenant.id,
            RuleDefinition.rule_key == "place_of_service.length.digits",
        )
    )
    assert old is not None and old.version == 1
    old_result = session.scalar(select(RuleResult).where(RuleResult.rule_definition_id == old.id))
    assert old_result is not None
    preview = rules.preview(
        session,
        org_a.scope,
        file.id,
        ingestion.file_keys,
        field="place_of_service",
        type_="one_of",
        params={"values": ["11", "21"]},
        severity="warning",
    )
    assert preview["flagged"] > 0 and preview["rows"] == file.row_count
    with pytest.raises(Conflict, match="length"):
        rules.draft_rule(
            session,
            org_a.scope,
            org_a.analyst,
            field="place_of_service",
            type_="length",
            params={"digits": 0},
            severity="blocker",
        )
    draft = rules.draft_rule(
        session,
        org_a.scope,
        org_a.analyst,
        field="place_of_service",
        type_="length",
        params={"digits": 2},
        severity="blocker",
        rule_key_=old.rule_key,
    )
    assert (draft.status, draft.version) == ("draft", 2)
    with pytest.raises(Conflict, match="already has a draft"):
        rules.draft_rule(
            session,
            org_a.scope,
            org_a.analyst2,
            field="place_of_service",
            type_="length",
            params={"digits": 2},
            severity="warning",
            rule_key_=old.rule_key,
        )
    with pytest.raises(rules.RuleFourEyes):
        rules.decide_rule(session, org_a.scope, org_a.analyst, draft.id, approve=True)
    with pytest.raises(Conflict, match="reason"):
        rules.decide_rule(session, org_a.scope, org_a.analyst2, draft.id, approve=False)
    rules.decide_rule(session, org_a.scope, org_a.analyst2, draft.id, approve=True)
    assert (draft.status, old.status, draft.decided_by) == ("active", "retired", org_a.analyst2.id)
    rules.run_rules(session, org_a.scope, org_a.analyst, file.id, ingestion.file_keys)
    # the old result still points at version 1: reproducible
    session.refresh(old_result)
    assert old_result.rule_definition_id == old.id
    assert session.scalar(select(RuleResult).where(RuleResult.rule_definition_id == draft.id))
    with pytest.raises(Conflict, match="only a draft"):
        rules.decide_rule(session, org_a.scope, org_a.analyst2, draft.id, approve=True)
    rejected = rules.draft_rule(
        session,
        org_a.scope,
        org_a.analyst,
        field="billed_amount",
        type_="between",
        params={"min": "0", "max": "1"},
        severity="warning",
    )
    rules.decide_rule(
        session, org_a.scope, org_a.manager, rejected.id, approve=False, reason="too strict"
    )
    assert (rejected.status, rejected.rejected_reason) == (RuleStatus.REJECTED, "too strict")
    actions = set(
        session.scalars(
            select(AuditLog.action).where(
                AuditLog.tenant_id == org_a.tenant.id, AuditLog.action.like("claims.rule.%")
            )
        )
    )
    assert {"claims.rule.drafted", "claims.rule.approved", "claims.rule.rejected"} <= actions


def test_formats_are_validated(session: Session, org_a: Org) -> None:
    client = service.create_client(session, org_a.scope, org_a.analyst, code="F1", name="P")
    with pytest.raises(Conflict):
        rules.set_formats(session, org_a.scope, org_a.analyst, client.id, date_format="DD.MM")
    with pytest.raises(Conflict):
        rules.set_formats(session, org_a.scope, org_a.analyst, client.id, amount_style="euro")


def test_rules_cant_run_before_review(session: Session, org_a: Org) -> None:
    client = service.create_client(session, org_a.scope, org_a.analyst, code="F2", name="P")
    f = service.register_file(
        session,
        org_a.scope,
        org_a.analyst,
        client.id,
        filename="x.csv",
        sha256="c" * 64,
        size_bytes=1,
        headers=["Claim"],
    )
    with pytest.raises(Conflict, match="under review"):
        rules.run_rules(session, org_a.scope, org_a.analyst, f.id, None)  # type: ignore[arg-type]


def test_tenant_isolation(session: Session, org_a: Org, org_b: Org, ingestion: Ingestion) -> None:
    file = _mapped_file(session, org_a, ingestion, ENTRIES[(6, 1)])
    rules.run_rules(session, org_a.scope, org_a.analyst, file.id, ingestion.file_keys)
    draft = rules.draft_rule(
        session,
        org_a.scope,
        org_a.analyst,
        field="claim_status",
        type_="one_of",
        params={"values": ["paid"]},
        severity="warning",
    )
    for call in (
        lambda: rules.results(session, org_b.scope, file.id),
        lambda: rules.run_rules(session, org_b.scope, org_b.analyst, file.id, ingestion.file_keys),
        lambda: rules.preview(
            session,
            org_b.scope,
            file.id,
            ingestion.file_keys,
            field="claim_id",
            type_="required",
            params={},
        ),
        lambda: rules.decide_rule(session, org_b.scope, org_b.analyst, draft.id, approve=True),
    ):
        with pytest.raises(NotFound):
            call()
    assert rules.list_rules(session, org_b.scope) == []


# ---------------------------------------------------------------- HTTP and roles


@pytest.fixture
def http(
    ingestion: Ingestion,
    session_factory: sessionmaker[Session],
    session: Session,
    org_a: Org,
    org_b: Org,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    from ai_platform_gateway import hooks, set_gateway, set_guard
    from ai_platform_observability.recorder import unregister_recorders
    from ai_platform_observability.redaction import set_content_redactor

    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    session.commit()
    saved = list(hooks.on_call_complete)
    with TestClient(create_app(session_factory, ingestion=ingestion)) as c:
        yield c
    unregister_recorders()
    hooks.on_call_complete[:] = saved
    set_guard(None)
    set_gateway(None)
    set_content_redactor(None)


def _login(c: TestClient, org: Org, user: Any) -> dict[str, str]:  # noqa: ANN401
    r = c.post(
        "/auth/login", data={"username": f"{org.tenant.slug}/{user.username}", "password": PASSWORD}
    )
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_http_rules_flow_and_roles(
    http: TestClient, session: Session, org_a: Org, org_b: Org, ingestion: Ingestion
) -> None:
    from ai_platform_gateway import set_gateway

    from .test_rules_engine import PROPOSALS, FakeModel

    file = _mapped_file(session, org_a, ingestion, ENTRIES[(7, 1)])
    session.commit()
    analyst, analyst2 = _login(http, org_a, org_a.analyst), _login(http, org_a, org_a.analyst2)
    viewer, other = _login(http, org_a, org_a.viewer), _login(http, org_b, org_b.analyst)
    fid = file.id
    assert http.post(f"/files/{fid}/rules/run", headers=viewer).status_code == 403
    assert http.post(f"/files/{fid}/rules/run", headers=other).status_code == 404
    run = http.post(f"/files/{fid}/rules/run", headers=analyst)
    assert run.status_code == 200, run.text
    assert run.json()["recommended_status"] in {"issues_sent", "ready_for_signoff"}
    res = http.get(f"/files/{fid}/rule-results", headers=viewer)
    assert res.status_code == 200 and res.json()["by_rule"] and res.json()["by_field"]
    assert http.get(f"/files/{fid}/rule-results", headers=other).status_code == 404
    body = {
        "field": "billed_amount",
        "type": "between",
        "params": {"min": "0", "max": "3000"},
        "severity": "warning",
    }
    prev = http.post(f"/files/{fid}/rules/preview", headers=analyst, json=body)
    assert prev.status_code == 200 and "flagged" in prev.json()
    assert (
        http.post(
            f"/files/{fid}/rules/preview", headers=analyst, json={**body, "type": "nonsense"}
        ).status_code
        == 422
    )
    bad = http.post("/rules", headers=analyst, json={**body, "params": {"min": "9", "max": "1"}})
    assert bad.status_code == 409
    assert http.post("/rules", headers=viewer, json=body).status_code == 403
    draft = http.post("/rules", headers=analyst, json=body)
    assert draft.status_code == 201 and draft.json()["status"] == "draft"
    rid = draft.json()["id"]
    assert (
        http.post(f"/rules/{rid}/decision", headers=analyst, json={"approve": True}).status_code
        == 403
    )  # four-eyes
    ok = http.post(f"/rules/{rid}/decision", headers=analyst2, json={"approve": True})
    assert ok.status_code == 200 and ok.json()["status"] == "active"
    drafts = http.get("/rules?status=draft", headers=viewer)
    assert drafts.status_code == 200 and drafts.json() == []
    set_gateway(FakeModel(PROPOSALS))  # type: ignore[arg-type]
    sug = http.post(f"/files/{fid}/rule-suggestions", headers=analyst, json={})
    assert sug.status_code == 200, sug.text
    out = sug.json()
    # hidden: the two built-in duplicates and the "between" rule approved just above
    assert out["hidden_duplicates"] == 3
    assert [s["type"] for s in out["suggestions"]] == ["not_greater_than", "unique"]
    for s in out["suggestions"]:
        assert s["suspicious"] == (s["flagged"] > 0.2 * s["rows"])
        assert s["warning"] == ("suspicious: review carefully" if s["suspicious"] else None)
    fmt = http.patch(
        f"/clients/{file.client_id}/formats", headers=analyst, json={"amount_style": "currency"}
    )
    assert fmt.status_code == 200 and fmt.json()["amount_style"] == "currency"
    page = http.get("/ui/rules")
    assert page.status_code == 200 and "Data-quality rules" in page.text
    assert uuid.UUID(rid)
