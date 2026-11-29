"""Failure paths of the SFTP and S3 sources: each fails cleanly with a short code, leaves
the remote file where it was (or tracked and unmoved), and never lets a password, key
material or secret reach an exception message, a log line, the source row or the audit log
(ADR 0016)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import boto3
import paramiko
import pytest
from ai_platform_auth.models import AuditLog
from botocore.exceptions import ClientError
from claims_onboarding import watch
from claims_onboarding.ingestion import remote
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.ingestion.remote import (
    S3Credentials,
    S3Source,
    SftpCredentials,
    SftpSource,
    SourceConfig,
    SourceError,
)
from claims_onboarding.models import FileSource, Intake, SourceObject
from moto import mock_aws
from sqlalchemy import select
from sqlalchemy.orm import Session

from .conftest import Org
from .sftp_fake import FakeSftpServer, key_line
from .watch_helpers import FAST, csv_bytes, make_client, make_source, put

PASSWORD = "SENTINEL-sftp-password-5c1e"
WRONG_PASSWORD = "SENTINEL-wrong-password-77aa"
KEY_MATERIAL = "SENTINEL-KEY-MATERIAL-b64b64b64b64"
PASSPHRASE = "SENTINEL-passphrase-0d9f"
SECRET_KEY = "SENTINEL-s3-secret-31c8"
SECRETS = (PASSWORD, WRONG_PASSWORD, KEY_MATERIAL, PASSPHRASE, SECRET_KEY)
BUCKET = "claims-drop"


@pytest.fixture(autouse=True)
def local_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "127.0.0.1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")


@pytest.fixture(autouse=True)
def _debug_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)  # paramiko and boto talk a lot at DEBUG


@pytest.fixture
def server(tmp_path: Path) -> Iterator[FakeSftpServer]:
    (tmp_path / "sftp" / "inbox").mkdir(parents=True)
    with FakeSftpServer(tmp_path / "sftp", password=PASSWORD) as s:
        yield s


@pytest.fixture
def s3() -> Iterator[Any]:
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield client


def assert_clean(session: Session, org: Org, caplog: pytest.LogCaptureFixture,
                 *texts: object) -> None:  # fmt: skip
    """No secret anywhere a failure leaves a trace."""
    session.expire_all()
    trail = [caplog.text, *map(str, texts)]
    trail += [str(s.last_error) for s in session.scalars(select(FileSource))]
    trail += [str(o.note) for o in session.scalars(select(SourceObject))]
    trail += [str(a.details) for a in session.scalars(
        select(AuditLog).where(AuditLog.tenant_id == org.tenant.id))]  # fmt: skip
    blob = "\n".join(trail)
    for secret in SECRETS:
        assert secret not in blob, secret


def last_audit(session: Session, org: Org) -> AuditLog:
    return session.scalars(
        select(AuditLog).where(AuditLog.tenant_id == org.tenant.id,
                               AuditLog.action == "claims.source.poll_failed")
        .order_by(AuditLog.created_at.desc())).first()  # type: ignore[return-value]  # fmt: skip


def _sftp_cfg(server: FakeSftpServer, host_key: str | None = None) -> SourceConfig:
    return SourceConfig(
        kind="sftp",
        path="/inbox",
        host="127.0.0.1",
        port=server.port,
        username=server.username,
        host_key=host_key or server.host_key_line,
    )


def _open(source: remote.RemoteSource) -> None:
    with source:
        pass


def _quick(**over: Any) -> dict[str, Any]:  # noqa: ANN401
    return {"settle_s": 0, "timeout_s": 5, "attempts": 1, "retry_delay": 0,
            "sleep": lambda _s: None} | over  # fmt: skip


# ---------------------------------------------------------------- unreadable private key


# a PEM-shaped file that holds no key, only a marker; the armour lines are built from parts so
# secret scanners (the detect-private-key hook) don't mistake this test data for a real key
_ARMOUR = "-----" + "{} OPENSSH PRIVATE KEY" + "-----"
GARBAGE_PEM = f"{_ARMOUR.format('BEGIN')}\n{KEY_MATERIAL}\n{_ARMOUR.format('END')}\n"


def test_an_unreadable_private_key_fails_before_anything_is_sent(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    cid = make_client(session, org_a)
    keys = {"private_key": GARBAGE_PEM, "passphrase": PASSPHRASE}
    source = make_source(session, org_a, ingestion, cid, server, credentials=keys)
    put(server.root / "inbox", "week1.csv", csv_bytes("k"))
    result = watch.poll_source(session, org_a.scope, source.id, ingestion, tuning=FAST,
                               triggered_by=org_a.analyst)  # fmt: skip
    assert (result.error, result.accepted) == ("auth_failed", 0)
    assert server.key_attempts == 0 and server.password_attempts == 0
    assert (server.root / "inbox" / "week1.csv").exists()
    assert session.scalars(select(Intake)).all() == []
    assert session.scalars(select(SourceObject)).all() == []
    session.refresh(source)
    assert source.last_error == "auth_failed" and source.polling_since is None
    assert last_audit(session, org_a).details["error"] == "auth_failed"
    assert_clean(session, org_a, caplog, result.to_json())


def test_the_source_error_for_a_bad_key_is_fixed_text(server: FakeSftpServer) -> None:
    creds = SftpCredentials(private_key=GARBAGE_PEM, passphrase=PASSPHRASE)
    with pytest.raises(SourceError) as info:
        _open(SftpSource(_sftp_cfg(server), creds, **_quick()))
    assert info.value.code == "auth_failed"
    for secret in SECRETS:
        assert secret not in str(info.value) and secret not in repr(info.value)
    assert PASSPHRASE not in repr(creds) and KEY_MATERIAL not in repr(creds)  # repr=False


# ---------------------------------------------------------------- host key, authentication


def test_a_host_key_mismatch_sends_nothing_and_leaks_nothing(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    cid = make_client(session, org_a)
    pinned = key_line(paramiko.ECDSAKey.generate())
    source = make_source(session, org_a, ingestion, cid, server, host_key=pinned)
    put(server.root / "inbox", "week1.csv", csv_bytes("m"))
    result = watch.poll_source(session, org_a.scope, source.id, ingestion, tuning=FAST,
                               triggered_by=org_a.analyst)  # fmt: skip
    assert (result.error, result.accepted) == ("host_key_mismatch", 0)
    assert server.password_attempts == 0 and server.key_attempts == 0
    assert (server.root / "inbox" / "week1.csv").exists()
    assert session.scalars(select(SourceObject)).all() == []
    assert last_audit(session, org_a).details["error"] == "host_key_mismatch"
    assert_clean(session, org_a, caplog, result.to_json())

    with pytest.raises(SourceError) as info:
        _open(SftpSource(_sftp_cfg(server, pinned), SftpCredentials(password=PASSWORD), **_quick()))
    assert info.value.code == "host_key_mismatch"
    assert PASSWORD not in str(info.value) and pinned not in str(info.value)


def test_a_refused_password_is_a_code_and_leaves_the_file(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    cid = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, cid, server,
                         credentials={"password": WRONG_PASSWORD})  # fmt: skip
    put(server.root / "inbox", "week1.csv", csv_bytes("a"))
    result = watch.poll_source(session, org_a.scope, source.id, ingestion, tuning=FAST,
                               triggered_by=org_a.analyst)  # fmt: skip
    assert (result.error, result.accepted) == ("auth_failed", 0)
    assert server.password_attempts == 1  # one try; a refusal is never retried
    assert (server.root / "inbox" / "week1.csv").exists()
    assert session.scalars(select(Intake)).all() == []
    assert_clean(session, org_a, caplog, result.to_json())

    with pytest.raises(SourceError) as info:
        _open(SftpSource(_sftp_cfg(server), SftpCredentials(password=WRONG_PASSWORD), **_quick()))
    assert info.value.code == "auth_failed" and WRONG_PASSWORD not in str(info.value)
    assert server.password_attempts == 2


def test_a_source_with_no_credentials_stored_fails_as_auth(server: FakeSftpServer) -> None:
    with pytest.raises(SourceError) as info:
        _open(SftpSource(_sftp_cfg(server), SftpCredentials(), **_quick()))
    assert info.value.code == "auth_failed"


# ---------------------------------------------------------------- listing


def test_a_missing_sftp_folder_is_a_list_error(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    cid = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, cid, server, path="/not-there")
    result = watch.poll_source(session, org_a.scope, source.id, ingestion, tuning=FAST,
                               triggered_by=org_a.analyst)  # fmt: skip
    assert (result.error, result.accepted) == ("list_failed", 0)
    assert session.scalars(select(SourceObject)).all() == []
    assert_clean(session, org_a, caplog, result.to_json())


def _s3_cfg(bucket: str = BUCKET) -> SourceConfig:
    return SourceConfig(kind="s3", path="incoming/", bucket=bucket, region="us-east-1")


def test_a_missing_bucket_is_a_list_error_without_the_secret(
    s3: Any,
    caplog: pytest.LogCaptureFixture,  # noqa: ANN401
) -> None:
    creds = S3Credentials(access_key_id="testing", secret_access_key=SECRET_KEY)
    with (
        pytest.raises(SourceError) as info,
        S3Source(_s3_cfg("no-such-bucket"), creds, **_quick()) as source,
    ):
        source.candidates()
    assert info.value.code == "list_failed" and SECRET_KEY not in str(info.value)
    assert SECRET_KEY not in caplog.text and SECRET_KEY not in repr(creds)


def test_an_s3_listing_error_through_the_poller(
    session: Session, org_a: Org, ingestion: Ingestion, s3: Any,  # noqa: ANN401
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    cid = make_client(session, org_a)
    source = watch.create_source(
        session, org_a.scope, org_a.manager, ingestion.file_keys, cid, kind="s3", name="b",
        bucket="no-such-bucket", path="incoming/",
        credentials={"access_key_id": "testing", "secret_access_key": SECRET_KEY})  # fmt: skip
    session.commit()
    result = watch.poll_source(session, org_a.scope, source.id, ingestion, tuning=FAST,
                               triggered_by=org_a.analyst)  # fmt: skip
    assert result.error == "list_failed"
    assert_clean(session, org_a, caplog, result.to_json())


# ---------------------------------------------------------------- moves


def test_an_s3_error_on_move_leaves_the_object_tracked_and_unmoved(
    session: Session, org_a: Org, ingestion: Ingestion, s3: Any,  # noqa: ANN401
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    cid = make_client(session, org_a)
    source = watch.create_source(
        session, org_a.scope, org_a.manager, ingestion.file_keys, cid, kind="s3", name="b",
        bucket=BUCKET, path="incoming/",
        credentials={"access_key_id": "testing", "secret_access_key": SECRET_KEY})  # fmt: skip
    session.commit()
    s3.put_object(Bucket=BUCKET, Key="incoming/week1.csv", Body=csv_bytes("s3"))

    def denied(self: S3Source, *_a: object, **_kw: object) -> str:
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no copy for you"}},
                          "CopyObject")  # fmt: skip

    monkeypatch.setattr(S3Source, "_move", denied)
    result = watch.poll_source(session, org_a.scope, source.id, ingestion, tuning=FAST,
                               triggered_by=org_a.analyst)  # fmt: skip
    assert (result.accepted, result.tracked_only, result.error) == (1, 1, None)
    keys = [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET)["Contents"]]
    assert keys == ["incoming/week1.csv"]  # still there, nothing half-copied
    row = session.scalars(select(SourceObject)).one()
    assert row.moved_to is None and row.note == "tracked only: couldn't move the file (ClientError)"
    assert len(session.scalars(select(Intake)).all()) == 1
    assert_clean(session, org_a, caplog, result.to_json())

    # and it isn't pulled again on the next run
    again = watch.poll_source(session, org_a.scope, source.id, ingestion, tuning=FAST,
                              triggered_by=org_a.analyst)  # fmt: skip
    assert (again.accepted, again.already_seen) == (0, 1)


def test_a_failed_move_reports_only_the_error_class(s3: Any) -> None:  # noqa: ANN401
    creds = S3Credentials(access_key_id="testing", secret_access_key=SECRET_KEY)
    s3.put_object(Bucket=BUCKET, Key="incoming/week1.csv", Body=b"x")
    with S3Source(_s3_cfg(), creds, **_quick()) as source:
        obj = next(o for o in source.candidates() if o.name == "week1.csv")
        s3.delete_object(Bucket=BUCKET, Key="incoming/week1.csv")  # the copy source is gone
        where, note = source.finish(obj, remote.PROCESSED, None)
    assert where is None and note is not None and note.startswith("tracked only")
    assert SECRET_KEY not in note and "week1" not in note
