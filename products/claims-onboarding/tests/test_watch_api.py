"""Watch folders over HTTP: roles, tenants, SSRF refusals at create and connect time, the
redirect rule for stored credentials, and credentials never leaking (ADR 0016)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from ai_platform_auth.models import AuditLog
from claims_onboarding import watch
from claims_onboarding.app import create_app
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.models import FileSource, SourceObject
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, PASSWORD, Org
from .sftp_fake import FakeSftpServer
from .watch_helpers import csv_bytes, make_client, make_source, put

SENTINEL = "SENTINEL-pw-7f3a9c-do-not-leak"
S3_SENTINEL = "SENTINEL-s3-secret-91d2e4"


@pytest.fixture(autouse=True)
def local_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "127.0.0.1")
    monkeypatch.setenv("CLAIMS_POLL_SETTLE_SECONDS", "0")
    monkeypatch.setenv("CLAIMS_POLL_MAX_FILES", "20")


@pytest.fixture
def server(tmp_path: Path) -> Iterator[FakeSftpServer]:
    (tmp_path / "sftp" / "inbox").mkdir(parents=True)
    with FakeSftpServer(tmp_path / "sftp", password=SENTINEL) as s:
        yield s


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
    r = c.post(
        "/auth/login", data={"username": f"{org.tenant.slug}/{user.username}", "password": PASSWORD}
    )
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def body(server: FakeSftpServer, **over: Any) -> dict[str, Any]:  # noqa: ANN401
    data: dict[str, Any] = {
        "kind": "sftp", "name": "drop", "host": "127.0.0.1", "port": server.port,
        "username": server.username, "path": "/inbox", "host_key": server.host_key_line,
        "credentials": {"password": SENTINEL},
    }  # fmt: skip
    data.update(over)
    return data


def test_roles_create_list_poll(
    http: TestClient, session: Session, org_a: Org, server: FakeSftpServer
) -> None:
    cid = make_client(session, org_a)
    admin, analyst = login(http, org_a, org_a.manager), login(http, org_a, org_a.analyst)
    viewer = login(http, org_a, org_a.viewer)
    url = f"/clients/{cid}/sources"
    assert http.post(url, json=body(server), headers=viewer).status_code == 403
    assert http.post(url, json=body(server), headers=analyst).status_code == 403
    made = http.post(url, json=body(server), headers=admin)
    assert made.status_code == 201, made.text
    sid = made.json()["id"]
    assert made.json()["has_credentials"] is True and "credentials" not in made.json()
    assert http.get(url, headers=viewer).status_code == 403
    assert [s["id"] for s in http.get(url, headers=analyst).json()] == [sid]
    assert (
        http.patch(f"/sources/{sid}", json={"enabled": False}, headers=analyst).status_code == 403
    )
    assert (
        http.patch(f"/sources/{sid}", json={"enabled": False}, headers=admin).json()["enabled"]
        is False
    )
    assert http.post(f"/sources/{sid}/poll", headers=viewer).status_code == 403

    put(server.root / "inbox", "week1.csv", csv_bytes("api"))
    r = http.post(f"/sources/{sid}/poll", headers=analyst)
    assert r.status_code == 200 and r.json()["accepted"] == 1 and r.json()["error"] is None
    objs = http.get(f"/sources/{sid}/objects", headers=analyst).json()
    assert [(o["path"], o["outcome"]) for o in objs] == [("/inbox/week1.csv", "accepted")]
    intakes = http.get("/files", headers=analyst)
    assert intakes.status_code == 200
    fid = intakes.json()[0]["id"]
    assert http.get(f"/files/{fid}/intake", headers=analyst).json()["source"] == "sftp"


def test_tenant_isolation(
    http: TestClient, session: Session, org_a: Org, org_b: Org, server: FakeSftpServer
) -> None:
    cid = make_client(session, org_a)
    a_admin = login(http, org_a, org_a.manager)
    b_admin, b_analyst = login(http, org_b, org_b.manager), login(http, org_b, org_b.analyst)
    sid = http.post(f"/clients/{cid}/sources", json=body(server), headers=a_admin).json()["id"]
    assert (
        http.post(f"/clients/{cid}/sources", json=body(server), headers=b_admin).status_code == 404
    )
    assert http.get(f"/clients/{cid}/sources", headers=b_analyst).status_code == 404
    assert http.get(f"/sources/{sid}/objects", headers=b_analyst).status_code == 404
    assert http.post(f"/sources/{sid}/poll", headers=b_analyst).status_code == 404
    assert http.patch(f"/sources/{sid}", json={"name": "x"}, headers=b_admin).status_code == 404
    assert server.connections == 0


@pytest.mark.parametrize(
    "host",
    ["localhost", "127.0.0.1", "10.1.2.3", "192.168.0.9", "172.16.5.5", "169.254.169.254",
     "::1", "fe80::1", "fd00::1", "::ffff:127.0.0.1", "0x7f.1", "2130706433", "0.0.0.0"],  # noqa: S104
)  # fmt: skip
def test_ssrf_hosts_are_refused_at_create(
    http: TestClient, session: Session, org_a: Org, server: FakeSftpServer,
    monkeypatch: pytest.MonkeyPatch, host: str,
) -> None:  # fmt: skip
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "")
    cid = make_client(session, org_a)
    r = http.post(f"/clients/{cid}/sources", json=body(server, host=host),
                  headers=login(http, org_a, org_a.manager))  # fmt: skip
    assert r.status_code == 422, r.text
    assert SENTINEL not in r.text
    assert session.scalars(select(FileSource)).all() == []


@pytest.mark.parametrize(
    "endpoint",
    ["http://169.254.169.254", "https://169.254.169.254/latest", "https://localhost:9000",
     "https://10.0.0.5", "https://[::1]", "http://127.0.0.1:9000", "ftp://example.com",
     "https://user:pw@example.com"],
)  # fmt: skip
def test_ssrf_endpoints_are_refused_for_s3(
    http: TestClient, session: Session, org_a: Org, monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "")
    cid = make_client(session, org_a)
    payload = {
        "kind": "s3",
        "name": "bucket",
        "bucket": "claims-drop",
        "path": "in/",
        "endpoint_url": endpoint,
        "credentials": {"access_key_id": "AKIAEXAMPLE", "secret_access_key": S3_SENTINEL},
    }
    r = http.post(f"/clients/{cid}/sources", json=payload,
                  headers=login(http, org_a, org_a.manager))  # fmt: skip
    assert r.status_code == 422 and S3_SENTINEL not in r.text
    assert session.scalars(select(FileSource)).all() == []


def test_host_removed_from_allowlist_is_refused_before_connecting(
    http: TestClient, session: Session, org_a: Org, ingestion: Ingestion,
    server: FakeSftpServer, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    cid = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, cid, server)
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "")
    r = http.post(f"/sources/{source.id}/poll", headers=login(http, org_a, org_a.analyst))
    assert r.status_code == 200 and r.json()["error"] == "host_refused"
    assert server.connections == 0 and "127.0.0.1" not in r.text


def test_stored_credentials_cannot_be_redirected(
    http: TestClient, session: Session, org_a: Org, server: FakeSftpServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "127.0.0.1,localhost")
    cid = make_client(session, org_a)
    admin = login(http, org_a, org_a.manager)
    sid = http.post(f"/clients/{cid}/sources", json=body(server), headers=admin).json()["id"]
    for change in ({"host": "localhost"}, {"port": server.port + 1}, {"username": "other"}):
        r = http.patch(f"/sources/{sid}", json=change, headers=admin)
        assert r.status_code == 422, (change, r.text)
    # re-entering the credentials with the change is fine
    ok = http.patch(f"/sources/{sid}", headers=admin,
                    json={"username": "client", "credentials": {"password": SENTINEL}})  # fmt: skip
    assert ok.status_code == 200
    # a harmless change needs none
    assert (
        http.patch(f"/sources/{sid}", json={"interval_minutes": 30}, headers=admin).status_code
        == 200
    )


def test_validation_errors_never_echo_credentials(
    http: TestClient, session: Session, org_a: Org, server: FakeSftpServer
) -> None:
    cid = make_client(session, org_a)
    admin = login(http, org_a, org_a.manager)
    bad = body(server, credentials={"password": SENTINEL, "unknown": SENTINEL})
    r = http.post(f"/clients/{cid}/sources", json=bad, headers=admin)
    assert r.status_code == 422 and SENTINEL not in r.text
    bad = body(server, interval_minutes=0, credentials={"password": SENTINEL, "private_key": 12})
    r = http.post(f"/clients/{cid}/sources", json=bad, headers=admin)
    assert r.status_code == 422 and SENTINEL not in r.text


def test_credentials_never_leak(
    http: TestClient, session: Session, org_a: Org, ingestion: Ingestion,
    server: FakeSftpServer, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    caplog.set_level(logging.DEBUG)
    cid = make_client(session, org_a)
    admin, analyst = login(http, org_a, org_a.manager), login(http, org_a, org_a.analyst)
    seen: list[str] = []
    created = http.post(f"/clients/{cid}/sources", json=body(server), headers=admin)
    sid = created.json()["id"]
    seen.append(created.text)
    seen.append(http.get(f"/clients/{cid}/sources", headers=analyst).text)
    seen.append(http.patch(f"/sources/{sid}", json={"name": "renamed"}, headers=admin).text)
    put(server.root / "inbox", "week1.csv", csv_bytes("leak"))
    seen.append(http.post(f"/sources/{sid}/poll", headers=analyst).text)
    seen.append(http.get(f"/sources/{sid}/objects", headers=analyst).text)
    assert all(SENTINEL not in t for t in seen)

    session.expire_all()
    row = session.scalars(select(FileSource)).one()
    assert row.credentials_enc is not None
    assert SENTINEL.encode() not in bytes(row.credentials_enc)  # sealed, not just encoded
    assert ingestion.file_keys.unseal(bytes(row.credentials_enc)) == {"password": SENTINEL}
    # every text/JSON column of the claims and auth schemas
    cols = session.execute(
        text(
            "select table_schema, table_name, column_name from information_schema.columns "
            "where table_schema in ('claims','auth') and data_type in "
            "('text','character varying','json','jsonb')"
        )
    ).all()
    for schema, table, column in cols:
        hit = session.scalar(
            text(f'select count(*) from {schema}."{table}" where "{column}"::text like :p'),  # noqa: S608
            {"p": f"%{SENTINEL}%"},
        )
        assert hit == 0, (schema, table, column)
    assert SENTINEL not in caplog.text
    actions = {a.action for a in session.scalars(select(AuditLog).where(
        AuditLog.tenant_id == org_a.tenant.id))}  # fmt: skip
    assert {"claims.source.created", "claims.source.updated", "claims.source.polled"} <= actions
    for entry in session.scalars(select(AuditLog).where(AuditLog.tenant_id == org_a.tenant.id)):
        assert SENTINEL not in str(entry.details)
    assert watch.recent_objects(session, org_a.scope, row.id)
    assert session.scalars(select(SourceObject)).all()
