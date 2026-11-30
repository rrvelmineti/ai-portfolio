"""The ingestion pipeline on Postgres: storage, encryption, duplicates, reports, retention,
overrides, tenant isolation, roles, and that raw values never leak into the DB or logs."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from ai_platform_auth import Conflict, NotFound
from ai_platform_auth.models import AuditLog
from claims_onboarding import service
from claims_onboarding.app import create_app
from claims_onboarding.ingestion import pipeline
from claims_onboarding.ingestion.crypto import canonical_row
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.ingestion.retention import purge_expired_raw, retention_days
from claims_onboarding.ingestion.sources import IncomingFile
from claims_onboarding.models import ClaimsFile, FileColumn, FileRow, FileStatus, Intake
from claims_onboarding.synthetic.dictionary import SYNTHETIC_DIR
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, PASSWORD, Org

SENTINEL = "Zebulon Quartermaine-Fakename"  # a value that must never leave the ciphertext
CSV = (
    f"Claim,Member Name,Billed\nC1,{SENTINEL},10.00\nC2,Ana Ruiz,=1+1\nC1,{SENTINEL},10.00\n"
    "TOTAL,,20.00\n"
).encode()
MANIFEST = json.loads((SYNTHETIC_DIR / "manifest.json").read_text("utf-8"))


def _client(session: Session, org: Org, code: str = "HP-1") -> uuid.UUID:
    return service.create_client(session, org.scope, org.analyst, code=code, name="Plan").id


def _ingest(
    session: Session,
    org: Org,
    client_id: uuid.UUID,
    ing: Ingestion,
    name: str = "jan.csv",
    data: bytes = CSV,
) -> pipeline.IntakeResult:
    incoming = IncomingFile(name, data, "upload", org.analyst.id)
    return pipeline.ingest(session, org.scope, org.analyst, client_id, incoming, ing)


def _actions(session: Session, org: Org) -> list[str]:
    return list(
        session.scalars(
            select(AuditLog.action)
            .where(AuditLog.tenant_id == org.tenant.id, AuditLog.action.like("claims.%"))
            .order_by(AuditLog.id)
        )
    )


# ---------------------------------------------------------------- accepted files


def test_accepted_file_is_stored_encrypted_with_encrypted_rows(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    result = _ingest(session, org_a, _client(session, org_a), ingestion)
    file, intake = result.file, result.intake
    assert result.accepted and file is not None
    assert (file.status, file.row_count, intake.status) == (FileStatus.RECEIVED, 3, "accepted")
    assert file.sha256 == hashlib.sha256(CSV).hexdigest() and file.intake_id == intake.id
    assert file.storage_key is not None and file.wrapped_key is not None
    stored = ingestion.store.get(file.storage_key)
    assert SENTINEL.encode() not in stored  # ciphertext at rest
    data_key = ingestion.file_keys.unwrap(file.wrapped_key)
    assert data_key.decrypt(stored) == CSV
    rows = session.scalars(
        select(FileRow).where(FileRow.file_id == file.id).order_by(FileRow.row_number)
    ).all()
    assert [data_key.decrypt_row(r.data) for r in rows] == [
        ["C1", SENTINEL, "10.00"],
        ["C2", "Ana Ruiz", "=1+1"],
        ["C1", SENTINEL, "10.00"],
    ]
    assert [r.line for r in rows] == [2, 3, 4] and [r.duplicate_of for r in rows] == [None, None, 1]
    masked = [r.masked or [] for r in rows]  # Phase 4: masked copies, names replaced
    assert masked[0] == masked[2] and masked[0][1] != SENTINEL
    # default-deny: a formula cell means "Billed" isn't positively all amounts -> masked
    assert len(masked[0][1]) == len(SENTINEL) and masked[0][2] != "10.00"
    assert masked[1][1] != "Ana Ruiz"
    plain = hashlib.sha256(canonical_row(["C1", SENTINEL, "10.00"])).hexdigest()
    assert rows[0].row_hash != plain and rows[0].hash_key == ingestion.hash_keys.current.key_id
    headers = session.scalars(
        select(FileColumn.header).where(FileColumn.file_id == file.id).order_by(FileColumn.position)
    ).all()
    assert list(headers) == ["Claim", "Member Name", "Billed"]

    report = intake.report
    assert report["detected"]["delimiter"] == "," and report["row_count"] == 3
    assert report["duplicate_rows"] == [{"row": 3, "line": 4, "duplicate_of": 1}]
    assert report["formula_cells"] == [{"row": 2, "line": 3, "column": "Billed"}]
    assert report["footer"] == {
        "label": "TOTAL",
        "row_count": 3,
        "totals": [{"column": "Billed", "footer": "20.00", "computed": "20.00", "matches": True}],
    }
    assert _actions(session, org_a)[-3:] == [
        "claims.file.registered",
        "claims.privacy.masked",
        "claims.intake.accepted",
    ]


def test_raw_values_never_reach_text_columns_audit_or_logs(
    session: Session, org_a: Org, ingestion: Ingestion, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    client_id = _client(session, org_a)
    _ingest(session, org_a, client_id, ingestion)
    _ingest(session, org_a, client_id, ingestion, name="again.csv")  # rejected duplicate
    session.flush()
    columns = session.execute(
        text(
            "SELECT table_schema, table_name, column_name FROM information_schema.columns "
            "WHERE table_schema IN ('claims', 'auth') AND data_type IN "
            "('text', 'character varying', 'jsonb', 'json')"
        )
    ).all()
    for schema, table, column in columns:
        hit = session.scalar(
            text(f'SELECT count(*) FROM "{schema}"."{table}" WHERE "{column}"::text LIKE :s'),  # noqa: S608
            {"s": f"%{SENTINEL}%"},
        )
        assert hit == 0, f"{schema}.{table}.{column}"
    assert SENTINEL not in caplog.text and "Ana Ruiz" not in caplog.text


# ---------------------------------------------------------------- rejections and duplicates


def test_rejected_file_never_becomes_a_file_and_is_never_stored(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    client_id = _client(session, org_a)
    result = _ingest(
        session,
        org_a,
        client_id,
        ingestion,
        name="../../evil.exe",
        data=b"MZ\x90\x00" + b"\x00" * 100,
    )
    assert not result.accepted and result.intake.status == "rejected"
    reasons = result.intake.reasons
    assert any("path" in r for r in reasons) and any("Windows executable" in r for r in reasons)
    assert result.intake.filename == "evil.exe"  # cleaned, display only
    assert session.scalar(select(ClaimsFile).where(ClaimsFile.client_id == client_id)) is None
    assert not any((ingestion.store.root).rglob("*.bin"))  # type: ignore[attr-defined]
    assert _actions(session, org_a)[-1] == "claims.intake.rejected"
    assert result.intake.report["rejected_reasons"] == reasons


def test_exact_duplicate_is_rejected_and_audited_near_duplicate_flagged(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    client_id = _client(session, org_a)
    first = _ingest(session, org_a, client_id, ingestion)
    assert first.file is not None
    again = _ingest(session, org_a, client_id, ingestion, name="renamed.csv")
    assert not again.accepted and "duplicate" in again.intake.reasons[0]
    details = session.scalar(
        select(AuditLog.details)
        .where(AuditLog.action == "claims.intake.rejected")
        .order_by(AuditLog.id.desc())
        .limit(1)
    )
    assert details is not None and details["duplicate_of"] == str(first.file.id)
    # same rows, different bytes (CRLF line endings) and name: accepted, flagged
    near = _ingest(
        session, org_a, client_id, ingestion, name="resent.csv", data=CSV.replace(b"\n", b"\r\n")
    )
    assert near.accepted and near.intake.report["near_duplicate_of"] == str(first.file.id)
    # the same file for another client is not a duplicate
    other = _ingest(session, org_a, _client(session, org_a, "HP-2"), ingestion)
    assert other.accepted and other.intake.report["near_duplicate_of"] is None


def test_parse_problems_reject_the_file(session: Session, org_a: Org, ingestion: Ingestion) -> None:
    result = _ingest(session, org_a, _client(session, org_a), ingestion, data=b"a,b\n1,2,3\n")
    assert not result.accepted
    assert any("don't have 2 fields" in r for r in result.intake.reasons)


def test_a_failing_database_step_removes_the_stored_object(
    session: Session, org_a: Org, ingestion: Ingestion, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: Any, **_k: Any) -> None:  # noqa: ANN401
        raise RuntimeError("database went away")

    monkeypatch.setattr(service, "register_file", boom)
    with pytest.raises(RuntimeError):
        _ingest(session, org_a, _client(session, org_a), ingestion)
    assert not any(ingestion.store.root.rglob("*.bin"))  # type: ignore[attr-defined]


# ---------------------------------------------------------------- overrides


def test_overrides_reparse_and_are_reused_for_the_next_file(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    client_id = _client(session, org_a)
    data = b"Report title\nClaim|Paid\nC1|1.00\nC2|2.00\nTOTAL|3.00\n"
    result = _ingest(session, org_a, client_id, ingestion, data=data)
    assert result.file is not None and result.intake.report["row_count"] == 2
    intake = pipeline.reparse(
        session, org_a.scope, org_a.analyst, result.file.id, {"footer_lines": 0}, ingestion
    )
    assert intake.report["row_count"] == 3 and intake.report["overrides_applied"] == {
        "footer_lines": 0
    }
    assert result.file.row_count == 3
    assert service.get_client(session, org_a.scope, client_id).parse_overrides == {
        "footer_lines": 0
    }
    nxt = _ingest(
        session, org_a, client_id, ingestion, name="feb.csv", data=data.replace(b"C2", b"C9")
    )
    assert nxt.intake.report["row_count"] == 3  # the saved override was applied
    assert {"claims.file.reparsed", "claims.client.parse_overrides_saved"} <= set(
        _actions(session, org_a)
    )
    with pytest.raises(Conflict, match="invalid override"):
        pipeline.reparse(
            session, org_a.scope, org_a.analyst, result.file.id, {"delimiter": ";"}, ingestion
        )
    with pytest.raises(Conflict, match="can't be parsed with these settings"):
        pipeline.reparse(
            session, org_a.scope, org_a.analyst, result.file.id, {"header_line": 99}, ingestion
        )
    service.transition(session, org_a.scope, org_a.analyst, result.file.id, FileStatus.MASKED)
    # a masked file with no mappings can still be re-parsed (and is masked again)...
    pipeline.reparse(session, org_a.scope, org_a.analyst, result.file.id, {}, ingestion)
    # ...but not once a column has a mapping, and not once it is mapped
    column = service.file_columns(session, org_a.scope, result.file.id)[0]
    service.suggest_mapping(session, org_a.scope, org_a.analyst, result.file.id,
                            file_column_id=column.id, target_field="claim_id")  # fmt: skip
    with pytest.raises(Conflict, match="already has mappings"):
        pipeline.reparse(session, org_a.scope, org_a.analyst, result.file.id, {}, ingestion)
    service.transition(session, org_a.scope, org_a.analyst, result.file.id, FileStatus.MAPPED)
    with pytest.raises(Conflict, match="only a file at received or masked"):
        pipeline.reparse(session, org_a.scope, org_a.analyst, result.file.id, {}, ingestion)


def test_metadata_only_files_cannot_be_reparsed(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    file = service.register_file(
        session,
        org_a.scope,
        org_a.analyst,
        _client(session, org_a),
        filename="seed.csv",
        sha256="a" * 64,
        size_bytes=1,
        headers=["Claim"],
    )
    with pytest.raises(Conflict, match="without its contents"):
        pipeline.reparse(session, org_a.scope, org_a.analyst, file.id, {}, ingestion)


# ---------------------------------------------------------------- retention


def test_retention_deletes_expired_raw_files_and_audits(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    client_id = _client(session, org_a)
    old = _ingest(session, org_a, client_id, ingestion).file
    fresh = _ingest(
        session, org_a, client_id, ingestion, name="feb.csv", data=CSV.replace(b"C2", b"C3")
    ).file
    assert old is not None and fresh is not None and old.storage_key and fresh.storage_key
    session.execute(
        text("UPDATE claims.files SET created_at = now() - interval '31 days' WHERE id = :i"),
        {"i": old.id},
    )
    session.expire_all()
    assert purge_expired_raw(session, ingestion.store, days=30) == 1
    with pytest.raises(FileNotFoundError):
        ingestion.store.get(old.storage_key)
    assert ingestion.store.get(fresh.storage_key)  # kept
    old_row = session.get(ClaimsFile, old.id)
    assert old_row is not None and old_row.raw_deleted_at is not None
    details = session.scalar(
        select(AuditLog.details).where(
            AuditLog.action == "claims.raw_file.deleted", AuditLog.resource_id == str(old.id)
        )
    )
    assert details == {"age_days": 31, "retention_days": 30}
    assert purge_expired_raw(session, ingestion.store, days=30) == 0  # idempotent
    with pytest.raises(Conflict, match="deleted by the retention policy"):
        pipeline.reparse(session, org_a.scope, org_a.analyst, old.id, {}, ingestion)
    assert retention_days({}) == 30 and retention_days({"CLAIMS_RAW_RETENTION_DAYS": "7"}) == 7
    with pytest.raises(ValueError, match="at least 1"):
        retention_days({"CLAIMS_RAW_RETENTION_DAYS": "0"})


def test_purge_cli(
    monkeypatch: pytest.MonkeyPatch, db_url: Any, tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:  # noqa: ANN401
    from claims_onboarding.ingestion.__main__ import main

    assert main(["nope"]) == 2
    monkeypatch.setenv("DATABASE_URL", db_url.render_as_string(hide_password=False))
    monkeypatch.setenv("CLAIMS_STORAGE_DIR", str(tmp_path))
    assert main(["purge"]) == 0
    assert "raw files deleted:" in capsys.readouterr().out


# ---------------------------------------------------------------- tenant isolation


def test_intakes_rows_and_reports_are_tenant_isolated(
    session: Session, org_a: Org, org_b: Org, ingestion: Ingestion
) -> None:
    result = _ingest(session, org_a, _client(session, org_a), ingestion)
    assert result.file is not None
    with pytest.raises(NotFound):
        pipeline.intake_for(session, org_b.scope, result.intake.id)
    with pytest.raises(NotFound):
        pipeline.reparse(session, org_b.scope, org_b.analyst, result.file.id, {}, ingestion)
    with pytest.raises(NotFound):  # can't upload into another tenant's client
        _ingest(session, org_b, result.file.client_id, ingestion)
    assert pipeline.file_id_for_intake(session, org_b.scope, result.intake.id) is None
    # the same file in another tenant hashes differently (per-tenant HMAC)
    theirs = _ingest(session, org_b, _client(session, org_b), ingestion)
    assert theirs.file is not None and theirs.file.rows_hash != result.file.rows_hash
    assert (
        session.scalar(
            select(Intake).where(Intake.tenant_id == org_b.tenant.id, Intake.id == result.intake.id)
        )
        is None
    )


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


def test_http_upload_report_and_overrides(http: TestClient, org_a: Org, org_b: Org) -> None:
    analyst, viewer = _login(http, org_a, org_a.analyst), _login(http, org_a, org_a.viewer)
    cid = http.post("/clients", headers=analyst, json={"code": "HP-9", "name": "P"}).json()["id"]
    up = http.post(
        f"/clients/{cid}/files", headers=analyst, files={"file": ("jan.csv", CSV, "text/csv")}
    )
    assert up.status_code == 201 and up.json()["status"] == "accepted"
    body = up.json()
    assert SENTINEL not in up.text  # the report carries no values
    fid, iid = body["file_id"], body["intake_id"]
    assert http.get(f"/intakes/{iid}", headers=analyst).json()["report"] == body["report"]
    assert http.get(f"/files/{fid}/intake", headers=analyst).json()["intake_id"] == iid
    patched = http.patch(f"/files/{fid}/parse-overrides", headers=analyst, json={"footer_lines": 0})
    assert patched.status_code == 200 and patched.json()["report"]["row_count"] == 4
    bad = http.patch(f"/files/{fid}/parse-overrides", headers=analyst, json={"delimiter": ";"})
    assert bad.status_code == 422
    dup = http.post(
        f"/clients/{cid}/files", headers=analyst, files={"file": ("copy.csv", CSV, "text/csv")}
    )
    assert dup.status_code == 422 and dup.json()["status"] == "rejected"
    assert (
        dup.json()["file_id"] is None and "duplicate" in dup.json()["report"]["rejected_reasons"][0]
    )
    # roles: analyst+ only for upload, reports and overrides
    for r in (
        http.post(f"/clients/{cid}/files", headers=viewer, files={"file": ("v.csv", CSV)}),
        http.get(f"/intakes/{iid}", headers=viewer),
        http.get(f"/files/{fid}/intake", headers=viewer),
        http.patch(f"/files/{fid}/parse-overrides", headers=viewer, json={}),
    ):
        assert r.status_code == 403
    # other tenants: 404
    b = _login(http, org_b, org_b.analyst)
    assert http.get(f"/intakes/{iid}", headers=b).status_code == 404
    assert http.patch(f"/files/{fid}/parse-overrides", headers=b, json={}).status_code == 404


def test_http_rejects_oversized_uploads_and_needs_ingestion(
    http: TestClient, org_a: Org, ingestion: Ingestion, session_factory: sessionmaker[Session]
) -> None:
    analyst = _login(http, org_a, org_a.analyst)
    cid = http.post("/clients", headers=analyst, json={"code": "HP-8", "name": "P"}).json()["id"]
    big = b"a,b\n" + b"1,2\n" * (ingestion.limits.max_bytes // 4 + 10)
    r = http.post(f"/clients/{cid}/files", headers=analyst, files={"file": ("big.csv", big)})
    assert r.status_code == 422 and "limit" in r.json()["report"]["rejected_reasons"][0]
    with TestClient(create_app(session_factory)) as plain:  # no keys configured
        h2 = _login(plain, org_a, org_a.analyst)
        r = plain.post(f"/clients/{cid}/files", headers=h2, files={"file": ("a.csv", CSV)})
        assert r.status_code == 503


def test_http_intake_screen(http: TestClient) -> None:
    r = http.get("/ui/intake")
    assert r.status_code == 200 and "<h1>Intake</h1>" in r.text
    assert "default-src 'none'" in r.headers["Content-Security-Policy"]
    assert 'value="&#9;"' in r.text


def test_every_synthetic_file_uploads_end_to_end(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    """All 20 files through the full pipeline: accepted, rows equal to the manifest."""
    for entry in MANIFEST["files"]:
        client_id = _client(session, org_a, f"C{entry['client']}W{entry['week']}")
        data = (SYNTHETIC_DIR / entry["path"]).read_bytes()
        result = _ingest(
            session, org_a, client_id, ingestion, name=entry["path"].rsplit("/", 1)[1], data=data
        )
        assert result.accepted, (entry["path"], result.intake.reasons)
        assert result.file is not None and result.file.row_count == entry["rows"]
        footer = result.intake.report["footer"]
        if entry["format"]["footer_lines"]:
            # the client's footer total was made before errors were planted: it reconciles
            # with the rows exactly when no billed amount was broken
            errors = json.loads((SYNTHETIC_DIR / entry["error_key"]["path"]).read_text("utf-8"))
            billed_broken = any(e["field"] == "billed_amount" for e in errors["errors"])
            assert footer is not None and footer["row_count"] == entry["rows"]
            assert [t["matches"] for t in footer["totals"]] == [not billed_broken]
        else:
            assert footer is None
