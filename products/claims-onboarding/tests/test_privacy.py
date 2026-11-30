"""Phase 4 on Postgres: masking at intake, the DB-level delete guard, the status guard,
privacy reports, corrections, tenant isolation, roles, and that no PII reaches a model."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any, cast

import pytest
from ai_platform_auth import Conflict, NotFound
from ai_platform_auth.models import AuditLog
from ai_platform_gateway.testing import FakeProvider, fake_gateway
from claims_onboarding import service
from claims_onboarding.app import create_app
from claims_onboarding.db import CLAIMS_GRANTS
from claims_onboarding.ingestion import pipeline
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.ingestion.sources import IncomingFile
from claims_onboarding.models import ClaimsFile, Client, FileRow, FileStatus, PrivacyReport
from claims_onboarding.privacy import service as privacy
from claims_onboarding.privacy.classify import ALL_TYPES
from claims_onboarding.synthetic.dictionary import SYNTHETIC_DIR
from fastapi.testclient import TestClient
from sqlalchemy import CursorResult, select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, PASSWORD, Org

MANIFEST = json.loads((SYNTHETIC_DIR / "manifest.json").read_text("utf-8"))
ENTRIES = {(e["client"], e["week"]): e for e in MANIFEST["files"]}
TYPE_NAMES = tuple(t for t in ALL_TYPES if t != "NONE")


def _client(session: Session, org: Org, code: str = "HP-1") -> uuid.UUID:
    return service.create_client(session, org.scope, org.analyst, code=code, name="Plan").id


def _ingest_entry(
    session: Session, org: Org, client_id: uuid.UUID, ing: Ingestion, entry: dict[str, Any]
) -> ClaimsFile:
    data = (SYNTHETIC_DIR / entry["path"]).read_bytes()
    incoming = IncomingFile(entry["path"].rsplit("/", 1)[1], data, "upload", org.analyst.id)
    result = pipeline.ingest(session, org.scope, org.analyst, client_id, incoming, ing)
    assert result.file is not None, result.intake.reasons
    return result.file


def _pii_headers(entry: dict[str, Any]) -> dict[str, str]:
    key = json.loads((SYNTHETIC_DIR / entry["pii_key"]["path"]).read_text("utf-8"))
    return {c["header"]: c["pii_type"] for c in key["columns"] if c["pii_type"] != "NONE"}


def _rows(session: Session, ing: Ingestion, file: ClaimsFile) -> list[tuple[list[str], list[str]]]:
    """(original, masked) per row; originals decrypted locally, as the rules engine does."""
    assert file.wrapped_key is not None
    key = ing.file_keys.unwrap(file.wrapped_key)
    rows = session.scalars(
        select(FileRow).where(FileRow.file_id == file.id).order_by(FileRow.row_number)
    ).all()
    return [(key.decrypt_row(r.data), list(r.masked or [])) for r in rows]


def _actions(session: Session, org: Org) -> list[str]:
    return list(session.scalars(select(AuditLog.action).where(
        AuditLog.tenant_id == org.tenant.id, AuditLog.action.like("claims.privacy.%"))
        .order_by(AuditLog.id)))  # fmt: skip


# ---------------------------------------------------------------- masking at intake


def test_intake_masks_every_pii_column_with_consistent_surrogates(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    entry = ENTRIES[(1, 1)]
    file = _ingest_entry(session, org_a, _client(session, org_a), ingestion, entry)
    headers = [c.header for c in service.file_columns(session, org_a.scope, file.id)]
    pii = _pii_headers(entry)
    rows = _rows(session, ingestion, file)
    assert len(rows) == entry["rows"] and all(len(m) == len(headers) for _, m in rows)
    seen: dict[tuple[int, str], str] = {}
    for original, masked in rows:
        for i, (header, value, out) in enumerate(zip(headers, original, masked, strict=True)):
            if header not in pii:
                assert out == value  # not PII: kept as is (amounts, codes...)
                continue
            if not value.strip():
                continue
            assert out != value, header
            assert not any(t.casefold() in out.casefold() for t in TYPE_NAMES)
            if pii[header] in {"DATE", "DATE_OF_BIRTH"}:
                assert "#" in out or out == "90+"
            elif pii[header] != "ZIP_CODE":
                assert len(out) == len(value)  # format-preserving
            # same input -> same surrogate everywhere in the file
            assert seen.setdefault((i, value), out) == out
    assert file.status == FileStatus.RECEIVED
    report = privacy.get_report(session, org_a.scope, file.id).report
    assert report["rows"] == entry["rows"] and sum(report["masked_counts"].values()) > 0
    service.transition(session, org_a.scope, org_a.analyst, file.id, FileStatus.MASKED)
    assert file.status == FileStatus.MASKED


def test_the_same_value_gets_different_surrogates_in_different_files(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    client_id = _client(session, org_a)
    week1 = _ingest_entry(session, org_a, client_id, ingestion, ENTRIES[(2, 1)])
    week2 = _ingest_entry(session, org_a, client_id, ingestion, ENTRIES[(2, 2)])
    headers = [c.header for c in service.file_columns(session, org_a.scope, week1.id)]
    pii = _pii_headers(ENTRIES[(2, 1)])
    ids = [i for i, h in enumerate(headers) if pii.get(h) in {"MEMBER_ID", "NPI", "IDENTIFIER"}]

    def surrogates(file: ClaimsFile) -> dict[tuple[int, str], str]:
        return {(i, o[i]): m[i] for o, m in _rows(session, ingestion, file) for i in ids
                if o[i].strip()}  # fmt: skip

    first, second = surrogates(week1), surrogates(week2)
    shared = set(first) & set(second)
    assert shared, "the synthetic weeks share providers and members"
    assert all(first[v] != second[v] for v in shared)


def test_privacy_report_has_no_values(session: Session, org_a: Org, ingestion: Ingestion) -> None:
    file = _ingest_entry(session, org_a, _client(session, org_a), ingestion, ENTRIES[(3, 1)])
    dumped = json.dumps(privacy.get_report(session, org_a.scope, file.id).report)
    headers = {c.header for c in service.file_columns(session, org_a.scope, file.id)}
    for original, masked in _rows(session, ingestion, file):
        for value in {*original, *masked} - headers:
            if len(value) >= 4:
                assert f'"{value}"' not in dumped


# ---------------------------------------------------------------- the model context


def test_model_context_is_headers_plus_masked_sample_rows(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    file = _ingest_entry(session, org_a, _client(session, org_a), ingestion, ENTRIES[(1, 1)])
    context = privacy.build_model_context(session, org_a.scope, file.id)
    rows = _rows(session, ingestion, file)
    assert context["headers"] == [
        c.header for c in service.file_columns(session, org_a.scope, file.id)
    ]
    assert context["sample_rows"] == [m for _, m in rows[:5]]
    assert len(privacy.build_model_context(session, org_a.scope, file.id, n=2)["sample_rows"]) == 2


def test_no_pii_reaches_a_model_for_any_synthetic_file(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    """For all 20 files: a fake gateway captures every prompt; no original value of any of
    the file's PII columns (per its PII key) appears in its prompt: not as a value, and (8+
    characters) not inside any text. Shorter values aren't searched as substrings: a
    5-digit ZIP turns up inside an unrelated 10-digit surrogate by chance."""
    provider = FakeProvider("anthropic", ["ok"])
    gateway = fake_gateway({"anthropic": provider})
    checked = 0
    for entry in MANIFEST["files"]:
        client_id = _client(session, org_a, f"C{entry['client']}W{entry['week']}")
        file = _ingest_entry(session, org_a, client_id, ingestion, entry)
        context = privacy.build_model_context(session, org_a.scope, file.id)
        gateway.complete(json.dumps(context), "default", system="Map these columns.")
        request = provider.requests[-1]
        sent = [m.model_dump(mode="json") for m in request.messages]
        text_sent = json.dumps(sent) + (request.system or "")
        values_sent = _strings(sent)
        pii = [i for i, h in enumerate(context["headers"]) if h in _pii_headers(entry)]
        originals = {o[i] for o, _ in _rows(session, ingestion, file) for i in pii
                     if len(o[i].strip()) >= 2}  # fmt: skip
        leaked = (originals & values_sent) | {
            v for v in originals if len(v) >= 8 and v in text_sent}  # fmt: skip
        assert not leaked, (entry["path"], sorted(leaked)[:10])
        checked += len(originals)
    assert len(provider.requests) == len(MANIFEST["files"]) and checked > 10_000


def _strings(node: object) -> set[str]:
    """Every string in a captured message, descending into JSON text (the context)."""
    if isinstance(node, dict):
        node = list(node.values())
    if isinstance(node, list):
        return set().union(*(_strings(v) for v in node)) if node else set()
    if not isinstance(node, str):
        return set()
    if node.startswith("{"):
        try:
            return {node} | _strings(json.loads(node))
        except ValueError:
            pass
    return {node}


def test_no_model_context_without_a_privacy_report(session: Session, org_a: Org) -> None:
    client_id = _client(session, org_a)
    file = service.register_file(session, org_a.scope, org_a.analyst, client_id, filename="x.csv",
                                 sha256="b" * 64, size_bytes=1, headers=["Claim"])  # fmt: skip
    with pytest.raises(NotFound, match="no privacy report"):
        privacy.build_model_context(session, org_a.scope, file.id)


# ---------------------------------------------------------------- corrections


def test_corrections_remask_the_file_persist_for_the_client_and_are_audited(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    client_id = _client(session, org_a)
    entry = ENTRIES[(4, 1)]
    file = _ingest_entry(session, org_a, client_id, ingestion, entry)
    headers = [c.header for c in service.file_columns(session, org_a.scope, file.id)]
    plain = next(h for h in headers if h not in _pii_headers(entry))
    i = headers.index(plain)
    before = _rows(session, ingestion, file)
    assert all(m[i] == o[i] for o, m in before)
    report = privacy.correct_classifications(session, org_a.scope, org_a.analyst, file.id,
                                             {plain: "IDENTIFIER"}, ingestion.hash_keys,
                                             ingestion.file_keys)  # fmt: skip
    column = next(c for c in report.report["columns"] if c["header"] == plain)
    assert (column["type"], column["method"], column["masked"]) == (
        "IDENTIFIER",
        "correction",
        True,
    )
    session.expire_all()
    after = _rows(session, ingestion, file)
    assert all(m[i] != o[i] for o, m in after if o[i].strip())
    client = session.get(Client, client_id)
    assert client is not None and client.pii_overrides == {plain: "IDENTIFIER"}
    assert _actions(session, org_a)[-2:] == [
        "claims.privacy.masked", "claims.privacy.classification_corrected"]  # fmt: skip
    # the next file of this client uses the correction from the start
    week2 = _ingest_entry(session, org_a, client_id, ingestion, ENTRIES[(4, 2)])
    report2 = privacy.get_report(session, org_a.scope, week2.id).report
    assert next(c for c in report2["columns"] if c["header"] == plain)["method"] == "correction"


def test_corrections_are_validated_and_only_before_mapping(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    file = _ingest_entry(session, org_a, _client(session, org_a), ingestion, ENTRIES[(5, 1)])
    header = service.file_columns(session, org_a.scope, file.id)[0].header
    args = (ingestion.hash_keys, ingestion.file_keys)
    with pytest.raises(Conflict, match="unknown type"):
        privacy.correct_classifications(session, org_a.scope, org_a.analyst, file.id,
                                        {header: "SECRET"}, *args)  # fmt: skip
    with pytest.raises(Conflict, match="not a column"):
        privacy.correct_classifications(session, org_a.scope, org_a.analyst, file.id,
                                        {"Nope": "PERSON"}, *args)  # fmt: skip
    service.transition(session, org_a.scope, org_a.analyst, file.id, FileStatus.MASKED)
    privacy.correct_classifications(
        session, org_a.scope, org_a.analyst, file.id, {header: "PERSON"}, *args
    )  # fmt: skip  (masked: allowed)
    service.transition(session, org_a.scope, org_a.analyst, file.id, FileStatus.MAPPED)
    with pytest.raises(Conflict, match="received or masked"):
        privacy.correct_classifications(session, org_a.scope, org_a.analyst, file.id,
                                        {header: "NONE"}, *args)  # fmt: skip


# ---------------------------------------------------------------- tenant isolation


def test_other_tenants_cannot_see_or_correct_a_privacy_report(
    session: Session, org_a: Org, org_b: Org, ingestion: Ingestion
) -> None:
    file = _ingest_entry(session, org_a, _client(session, org_a), ingestion, ENTRIES[(6, 1)])
    header = service.file_columns(session, org_a.scope, file.id)[0].header
    with pytest.raises(NotFound):
        privacy.get_report(session, org_b.scope, file.id)
    with pytest.raises(NotFound):
        privacy.build_model_context(session, org_b.scope, file.id)
    with pytest.raises(NotFound):
        privacy.correct_classifications(session, org_b.scope, org_b.analyst, file.id,
                                        {header: "PERSON"}, ingestion.hash_keys,
                                        ingestion.file_keys)  # fmt: skip


# ---------------------------------------------------------------- the DB-level delete guard


@pytest.fixture
def app_role(session: Session) -> Iterator[str]:
    """A role with exactly the app's claims grants, created inside the test transaction."""
    role = f"guard_test_{uuid.uuid4().hex[:8]}"
    session.execute(text(f'CREATE ROLE "{role}" NOLOGIN'))
    session.execute(text(f'GRANT USAGE ON SCHEMA claims TO "{role}"'))
    for table, privileges in CLAIMS_GRANTS.items():
        session.execute(text(f'GRANT {", ".join(privileges)} ON {table} TO "{role}"'))
    yield role
    session.execute(text("RESET ROLE"))


def _as_app(session: Session, role: str, sql: str, tenant: uuid.UUID | None = None,
            **params: object) -> int:  # fmt: skip
    """Run ``sql`` as the app role in a savepoint; return the row count."""
    with session.begin_nested():
        session.execute(text(f'SET LOCAL ROLE "{role}"'))
        if tenant is not None:
            session.execute(
                text("SELECT set_config('claims.tenant_id', :t, true)"), {"t": str(tenant)}
            )
        result = session.execute(text(sql), params)
        session.execute(text("RESET ROLE"))
        return int(cast("CursorResult[Any]", result).rowcount)


def test_db_refuses_deleting_derived_rows_past_received_even_with_direct_sql(
    session: Session, org_a: Org, org_b: Org, ingestion: Ingestion, app_role: str
) -> None:
    file = _ingest_entry(session, org_a, _client(session, org_a), ingestion, ENTRIES[(7, 1)])
    session.flush()
    delete_rows = "DELETE FROM claims.file_rows WHERE file_id = :f"
    delete_columns = "DELETE FROM claims.file_columns WHERE file_id = :f"
    # no tenant setting, or another tenant's: refused even at received
    for tenant in (None, org_b.tenant.id):
        with pytest.raises(DBAPIError, match="only be deleted inside their own tenant"):
            _as_app(session, app_role, delete_rows, tenant, f=file.id)
    # past received: refused, for rows and columns alike
    service.transition(session, org_a.scope, org_a.analyst, file.id, FileStatus.MASKED)
    session.flush()
    for sql in (delete_rows, delete_columns):
        with pytest.raises(DBAPIError, match="while their file is at received"):
            _as_app(session, app_role, sql, org_a.tenant.id, f=file.id)
    assert session.scalar(text("SELECT count(*) FROM claims.file_rows WHERE file_id = :f"),
                          {"f": file.id}) == ENTRIES[(7, 1)]["rows"]  # fmt: skip


def test_db_allows_deleting_derived_rows_at_received_in_the_own_tenant(
    session: Session, org_a: Org, ingestion: Ingestion, app_role: str
) -> None:
    file = _ingest_entry(session, org_a, _client(session, org_a), ingestion, ENTRIES[(8, 1)])
    session.flush()
    n = _as_app(session, app_role, "DELETE FROM claims.file_rows WHERE file_id = :f",
                org_a.tenant.id, f=file.id)  # fmt: skip
    assert n == ENTRIES[(8, 1)]["rows"]


def test_app_role_may_update_only_the_masked_column(
    session: Session, org_a: Org, ingestion: Ingestion, app_role: str
) -> None:
    file = _ingest_entry(session, org_a, _client(session, org_a), ingestion, ENTRIES[(9, 1)])
    session.flush()
    n = _as_app(session, app_role, "UPDATE claims.file_rows SET masked = masked WHERE file_id = :f",
                f=file.id)  # fmt: skip
    assert n == ENTRIES[(9, 1)]["rows"]
    for column in ("data", "row_hash", "blank"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            _as_app(session, app_role,
                    f"UPDATE claims.file_rows SET {column} = {column} WHERE file_id = :f",  # noqa: S608
                    f=file.id)  # fmt: skip


def test_reparse_sets_the_tenant_for_the_delete_guard(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    file = _ingest_entry(session, org_a, _client(session, org_a), ingestion, ENTRIES[(1, 1)])
    pipeline.reparse(session, org_a.scope, org_a.analyst, file.id, {}, ingestion)
    assert session.scalar(text("SELECT current_setting('claims.tenant_id', true)")) == str(
        org_a.tenant.id
    )
    assert session.scalar(select(PrivacyReport.report).where(PrivacyReport.file_id == file.id))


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
    from ai_platform_gateway import hooks, set_guard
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
    set_content_redactor(None)


def _login(c: TestClient, org: Org, user: Any) -> dict[str, str]:  # noqa: ANN401
    r = c.post(
        "/auth/login", data={"username": f"{org.tenant.slug}/{user.username}", "password": PASSWORD}
    )
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_http_privacy_report_and_corrections(http: TestClient, org_a: Org, org_b: Org) -> None:
    analyst, viewer = _login(http, org_a, org_a.analyst), _login(http, org_a, org_a.viewer)
    other = _login(http, org_b, org_b.analyst)
    cid = http.post("/clients", headers=analyst, json={"code": "HP-P", "name": "P"}).json()["id"]
    entry = ENTRIES[(10, 1)]
    data = (SYNTHETIC_DIR / entry["path"]).read_bytes()
    up = http.post(f"/clients/{cid}/files", headers=analyst,
                   files={"file": (entry["path"].rsplit("/", 1)[1], data)})  # fmt: skip
    assert up.status_code == 201, up.text
    fid = up.json()["file_id"]
    url = f"/files/{fid}/privacy-report"
    report = http.get(url, headers=analyst)
    assert report.status_code == 200 and report.json()["report"]["rows"] == entry["rows"]
    assert http.get(url, headers=viewer).status_code == 403
    assert http.get(url, headers=other).status_code == 404
    header = report.json()["report"]["columns"][0]["header"]
    patch = f"/files/{fid}/pii-classifications"
    assert http.patch(patch, headers=viewer, json={"columns": {header: "NONE"}}).status_code == 403
    assert http.patch(patch, headers=other, json={"columns": {header: "NONE"}}).status_code == 404
    assert (
        http.patch(patch, headers=analyst, json={"columns": {header: "BOGUS"}}).status_code == 422
    )
    fixed = http.patch(patch, headers=analyst, json={"columns": {header: "NONE"}})
    assert fixed.status_code == 200
    assert fixed.json()["report"]["columns"][0]["method"] == "correction"
    # the upload already masked the file (its privacy report exists); the correction kept it so
    assert http.get(f"/files/{fid}", headers=analyst).json()["status"] == "masked"
    again = http.post(f"/files/{fid}/transitions", headers=analyst, json={"to": "masked"})
    assert again.status_code == 409
