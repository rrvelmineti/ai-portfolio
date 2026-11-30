"""Mapping on Postgres: runs, stored suggestions, decisions (bulk approve, edit, reject),
learning from approvals through pgvector, tenant isolation, roles and audit."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from ai_platform_auth import Conflict, NotFound
from ai_platform_auth.models import AuditLog
from ai_platform_guardrails.injection.ml import set_prompt_classifier
from claims_onboarding import service
from claims_onboarding.app import create_app
from claims_onboarding.ingestion import pipeline
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.ingestion.sources import IncomingFile
from claims_onboarding.mapping import service as mapping
from claims_onboarding.mapping.embed import set_embedder
from claims_onboarding.mapping.retrieval import UNMAPPED
from claims_onboarding.models import (
    ClaimsFile,
    ColumnMapping,
    FileStatus,
    MappingExample,
    MappingRun,
)
from claims_onboarding.synthetic.dictionary import SYNTHETIC_DIR, load_dictionary
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, PASSWORD, Org
from .mapping_fakes import FakeEmbedder, KeywordClassifier, answer, scripted_gateway

MANIFEST = json.loads((SYNTHETIC_DIR / "manifest.json").read_text("utf-8"))
ENTRIES = {(e["client"], e["week"]): e for e in MANIFEST["files"]}


@pytest.fixture(autouse=True)
def _fakes() -> Iterator[FakeEmbedder]:
    set_prompt_classifier(KeywordClassifier())
    emb = FakeEmbedder()
    set_embedder(emb)
    yield emb
    set_embedder(None)
    set_prompt_classifier(None)


def _truth(entry: dict[str, Any]) -> list[str]:
    key = json.loads((SYNTHETIC_DIR / entry["mapping_key"]["path"]).read_text("utf-8"))
    return [c["target"] for c in key["columns"]]


def _key_model(entry: dict[str, Any], confidence: float = 0.95) -> Any:  # noqa: ANN401
    """A model that answers from the answer key (so outcomes are predictable)."""
    truth = _truth(entry)
    return scripted_gateway(
        lambda cols: answer([(c["index"], truth[c["index"]], confidence) for c in cols])
    )


def _masked_file(
    session: Session, org: Org, ing: Ingestion, client_id: uuid.UUID, entry: dict[str, Any]
) -> ClaimsFile:
    data = (SYNTHETIC_DIR / entry["path"]).read_bytes()
    incoming = IncomingFile(entry["path"].rsplit("/", 1)[1], data, "upload", org.analyst.id)
    result = pipeline.ingest(session, org.scope, org.analyst, client_id, incoming, ing)
    assert result.file is not None, result.intake.reasons
    service.transition(session, org.scope, org.analyst, result.file.id, FileStatus.MASKED)
    return result.file


def _client(session: Session, org: Org, code: str = "HP-M") -> uuid.UUID:
    return service.create_client(session, org.scope, org.analyst, code=code, name="Plan").id


def test_run_stores_confident_suggestions_and_keeps_the_rest_in_the_run(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    entry = ENTRIES[(1, 1)]
    file = _masked_file(session, org_a, ingestion, _client(session, org_a), entry)
    gw, provider = _key_model(entry)
    run = mapping.run(session, org_a.scope, org_a.analyst, file.id, gateway=gw)
    assert file.status == FileStatus.MAPPED and len(provider.requests) == 1
    sent = provider.requests[0].messages[-1].text()
    assert "<<<UNTRUSTED" in sent
    view = mapping.view(session, org_a.scope, file.id)
    assert view["run"]["id"] == run.id and len(view["columns"]) == len(_truth(entry))
    stored = session.scalars(select(ColumnMapping).where(ColumnMapping.file_id == file.id)).all()
    suggested = [c for c in view["columns"] if c["decision"] == "suggest"]
    assert len(stored) == len(suggested) > 0
    for m in stored:
        assert m.status == "suggested" and m.run_id == run.id and m.reason and m.sources
        assert m.confidence is not None and m.model and m.model.startswith("heuristics")
    assert run.input_tokens == 1500 and run.result["column_texts"]
    actions = session.scalars(
        select(AuditLog.action).where(
            AuditLog.tenant_id == org_a.tenant.id, AuditLog.action.like("claims.mapping.%")
        )
    ).all()
    assert "claims.mapping.run" in actions and "claims.mapping.suggested" in actions
    with pytest.raises(Conflict, match="masked file"):
        mapping.run(session, org_a.scope, org_a.analyst, file.id, gateway=gw)


def test_decisions_bulk_approve_edit_reject_and_learning(
    session: Session, org_a: Org, ingestion: Ingestion, _fakes: FakeEmbedder
) -> None:
    client_id = _client(session, org_a)
    week1 = ENTRIES[(2, 1)]
    file = _masked_file(session, org_a, ingestion, client_id, week1)
    gw, _ = _key_model(week1)
    mapping.run(session, org_a.scope, org_a.analyst, file.id, gateway=gw)
    view = mapping.view(session, org_a.scope, file.id)
    truth = _truth(week1)
    decisions = []
    for c in view["columns"]:
        if c["mapping"] and c["mapping"]["status"] == "suggested":
            ok = c["mapping"]["target_field"] == truth[c["position"]]
            decisions.append(
                mapping.Decision(
                    file_column_id=c["file_column_id"], action="approve" if ok else "reject"
                )
            )
        else:  # abstained: the analyst chooses
            decisions.append(
                mapping.Decision(
                    file_column_id=c["file_column_id"], action="edit", target=truth[c["position"]]
                )
            )
    mapping.decide(session, org_a.scope, org_a.analyst, file.id, decisions)
    approved = session.scalars(
        select(ColumnMapping).where(
            ColumnMapping.file_id == file.id, ColumnMapping.status == "approved"
        )
    ).all()
    examples = session.scalars(
        select(MappingExample).where(MappingExample.tenant_id == org_a.tenant.id)
    ).all()
    assert len(approved) == len(examples) >= len(truth) - 1
    assert {e.target for e in examples} <= {*truth, UNMAPPED}
    # withdrawing an approval (editing to another target) removes its example
    first = view["columns"][0]
    mapping.decide(
        session,
        org_a.scope,
        org_a.analyst,
        file.id,
        [mapping.Decision(file_column_id=first["file_column_id"], action="edit", target=UNMAPPED)],
    )
    targets = {
        e.target
        for e in session.scalars(
            select(MappingExample).where(MappingExample.tenant_id == org_a.tenant.id)
        ).all()
    }
    assert UNMAPPED in targets
    # week 2 of the same client: retrieval finds week 1's approvals in pgvector
    week2 = _masked_file(session, org_a, ingestion, client_id, ENTRIES[(2, 2)])
    index = mapping.PgIndex(session, org_a.scope, load_dictionary(), _fakes)
    text = mapping.latest_run(session, org_a.scope, file.id).result["column_texts"][1]
    hits = index.search(_fakes.embed([text], "query")[0], "approved", 3)
    assert hits and hits[0].similarity == pytest.approx(1.0, abs=1e-4)
    gw2, _ = _key_model(ENTRIES[(2, 2)])
    mapping.run(session, org_a.scope, org_a.analyst, week2.id, gateway=gw2)
    assert week2.status == FileStatus.MAPPED


def test_decisions_are_validated(session: Session, org_a: Org, ingestion: Ingestion) -> None:
    entry = ENTRIES[(3, 1)]
    file = _masked_file(session, org_a, ingestion, _client(session, org_a), entry)
    gw, _ = _key_model(entry, confidence=0.2)  # an unsure model: more abstentions
    mapping.run(session, org_a.scope, org_a.analyst, file.id, gateway=gw)
    view = mapping.view(session, org_a.scope, file.id)
    bare = next(c for c in view["columns"] if c["mapping"] is None)
    with pytest.raises(Conflict, match="no pending suggestion"):
        mapping.decide(
            session,
            org_a.scope,
            org_a.analyst,
            file.id,
            [mapping.Decision(file_column_id=bare["file_column_id"], action="approve")],
        )
    with pytest.raises(Conflict, match="unknown target"):
        mapping.decide(
            session,
            org_a.scope,
            org_a.analyst,
            file.id,
            [mapping.Decision(file_column_id=bare["file_column_id"], action="edit", target="nope")],
        )
    with pytest.raises(NotFound):
        mapping.decide(
            session,
            org_a.scope,
            org_a.analyst,
            file.id,
            [mapping.Decision(file_column_id=uuid.uuid4(), action="approve")],
        )


def test_a_failed_model_call_still_gives_suggestions(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    from ai_platform_gateway import GatewayError

    class Down:
        def complete(self, *_a: Any, **_k: Any) -> Any:  # noqa: ANN401
            raise GatewayError("no providers configured")

    file = _masked_file(session, org_a, ingestion, _client(session, org_a), ENTRIES[(4, 1)])
    run = mapping.run(session, org_a.scope, org_a.analyst, file.id, gateway=Down())
    assert run.config.endswith("(model call failed)") and run.result["llm"]["error"]
    assert mapping.view(session, org_a.scope, file.id)["run"]["model_error"]


def test_db_cache_reuses_a_successful_answer(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    entry = ENTRIES[(5, 1)]
    file = _masked_file(session, org_a, ingestion, _client(session, org_a), entry)
    gw, _ = _key_model(entry)
    run = mapping.run(session, org_a.scope, org_a.analyst, file.id, gateway=gw)
    assert run.cache_key
    cache = mapping.DbCache(session, org_a.scope)
    assert cache.get(run.cache_key) == run.result["llm"] and cache.get("0" * 64) is None


def test_tenant_isolation(session: Session, org_a: Org, org_b: Org, ingestion: Ingestion) -> None:
    entry = ENTRIES[(6, 1)]
    file = _masked_file(session, org_a, ingestion, _client(session, org_a), entry)
    gw, _ = _key_model(entry)
    mapping.run(session, org_a.scope, org_a.analyst, file.id, gateway=gw)
    with pytest.raises(NotFound):
        mapping.view(session, org_b.scope, file.id)
    with pytest.raises(NotFound):
        mapping.run(session, org_b.scope, org_b.analyst, file.id, gateway=gw)
    col = mapping.view(session, org_a.scope, file.id)["columns"][0]
    with pytest.raises(NotFound):
        mapping.decide(
            session,
            org_b.scope,
            org_b.analyst,
            file.id,
            [mapping.Decision(file_column_id=col["file_column_id"], action="approve")],
        )
    assert (
        mapping.DbCache(session, org_b.scope).get(
            session.scalar(select(MappingRun.cache_key).where(MappingRun.file_id == file.id)) or ""
        )
        is None
    )
    n = session.scalar(
        select(func.count())
        .select_from(MappingExample)
        .where(MappingExample.tenant_id == org_b.tenant.id)
    )
    assert n == 0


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


def test_http_suggest_view_and_bulk_decide(http: TestClient, org_a: Org, org_b: Org) -> None:
    from ai_platform_gateway import set_gateway

    analyst, viewer = _login(http, org_a, org_a.analyst), _login(http, org_a, org_a.viewer)
    other = _login(http, org_b, org_b.analyst)
    entry = ENTRIES[(7, 1)]
    gw, _ = _key_model(entry)
    set_gateway(gw)
    cid = http.post("/clients", headers=analyst, json={"code": "HP-H", "name": "P"}).json()["id"]
    up = http.post(
        f"/clients/{cid}/files",
        headers=analyst,
        files={"file": ("week1.csv", (SYNTHETIC_DIR / entry["path"]).read_bytes())},
    )
    fid = up.json()["file_id"]
    assert http.get(f"/files/{fid}", headers=analyst).json()["status"] == "masked"  # by upload
    url = f"/files/{fid}/suggestions"
    assert http.post(url, headers=viewer, json={}).status_code == 403
    assert http.post(url, headers=other, json={}).status_code == 404
    assert http.post(url, headers=analyst, json={"alias": "nope"}).status_code == 422
    made = http.post(url, headers=analyst, json={})
    assert made.status_code == 201, made.text
    body = made.json()
    assert body["file_status"] == "mapped" and body["run"]["config"].startswith("heuristics")
    assert http.get(url, headers=viewer).status_code == 200
    assert http.get(url, headers=other).status_code == 404
    pending = [c for c in body["columns"] if c["mapping"] and c["mapping"]["status"] == "suggested"]
    bulk = {
        "decisions": [{"file_column_id": c["file_column_id"], "action": "approve"} for c in pending]
    }
    dec = f"/files/{fid}/mapping-decisions"
    assert http.post(dec, headers=viewer, json=bulk).status_code == 403
    done = http.post(dec, headers=analyst, json=bulk)
    assert done.status_code == 200, done.text
    statuses = {c["mapping"]["status"] for c in done.json()["columns"] if c["mapping"]}
    assert statuses == {"approved"}
    page = http.get("/ui/mapping")
    assert page.status_code == 200 and "Column mapping" in page.text
    assert "default-src 'none'" in page.headers["content-security-policy"]


def test_a_rate_limited_embedder_does_not_fail_an_approval(
    http: TestClient, org_a: Org, session: Session
) -> None:
    """Approvals teach retrieval, but that is an optimisation: when the embedding provider is
    rate limited (a free tier's 429) the approval must still go through, and the audit log says
    the learning was skipped. The live browser walk hit this as an HTTP 500."""
    from ai_platform_auth.models import AuditLog
    from ai_platform_gateway.errors import RateLimited

    class Throttled(FakeEmbedder):
        def embed(self, texts: Any, kind: Any) -> list[list[float]]:  # noqa: ANN401
            raise RateLimited("429")

    analyst = _login(http, org_a, org_a.analyst)
    entry = ENTRIES[(7, 1)]
    cid = http.post("/clients", headers=analyst, json={"code": "HP-R", "name": "R"}).json()["id"]
    data = (SYNTHETIC_DIR / entry["path"]).read_bytes()
    up = http.post(f"/clients/{cid}/files", headers=analyst, files={"file": ("week1.csv", data)})
    fid = up.json()["file_id"]
    made = http.post(f"/files/{fid}/suggestions", headers=analyst, json={"signals": ["heuristics"]})
    assert made.status_code == 201, made.text
    pending = [c for c in made.json()["columns"]
               if c["mapping"] and c["mapping"]["status"] == "suggested"]  # fmt: skip
    assert pending
    set_embedder(Throttled())  # from here on every embedding call is rate limited
    decisions = [{"file_column_id": c["file_column_id"], "action": "approve"} for c in pending]
    bulk = http.post(f"/files/{fid}/mapping-decisions", headers=analyst,
                     json={"decisions": decisions})  # fmt: skip
    assert bulk.status_code == 200, bulk.text  # was an HTTP 500
    wanted = {c["file_column_id"] for c in pending}
    assert all(c["mapping"]["status"] == "approved" for c in bulk.json()["columns"]
               if c["file_column_id"] in wanted)  # fmt: skip
    skipped = session.scalar(select(AuditLog.id).where(
        AuditLog.action == "claims.mapping.learning_skipped"))  # fmt: skip
    assert skipped is not None
