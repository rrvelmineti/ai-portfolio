"""S3-compatible watch folders (moto), name safety on both sources, and the full pipeline
on three synthetic files through each source (ADR 0016)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import boto3
import pytest
from claims_onboarding import watch
from claims_onboarding.ingestion import remote
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.models import ClaimsFile, Intake, SourceObject
from claims_onboarding.synthetic.dictionary import SYNTHETIC_DIR
from moto import mock_aws
from sqlalchemy import select
from sqlalchemy.orm import Session

from .conftest import Org
from .sftp_fake import FakeSftpServer, regular
from .watch_helpers import FAST, csv_bytes, make_client, make_source, put

MANIFEST = json.loads((SYNTHETIC_DIR / "manifest.json").read_text("utf-8"))
BUCKET = "claims-drop"


@pytest.fixture(autouse=True)
def local_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "127.0.0.1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")


@pytest.fixture
def s3() -> Iterator[Any]:
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield client


@pytest.fixture
def server(tmp_path: Path) -> Iterator[FakeSftpServer]:
    (tmp_path / "sftp" / "inbox").mkdir(parents=True)
    with FakeSftpServer(tmp_path / "sftp") as s:
        yield s


def s3_source(session: Session, org: Org, ing: Ingestion, client_id: Any, **over: Any) -> Any:  # noqa: ANN401
    args: dict[str, Any] = {
        "kind": "s3", "name": "bucket", "bucket": BUCKET, "path": "incoming/",
        "credentials": {"access_key_id": "testing", "secret_access_key": "testing"},
    }  # fmt: skip
    args.update(over)
    source = watch.create_source(session, org.scope, org.manager, ing.file_keys, client_id, **args)
    session.commit()
    return source


def keys(s3: Any, prefix: str = "") -> list[str]:  # noqa: ANN401
    got = s3.list_objects_v2(Bucket=BUCKET, Prefix=prefix).get("Contents", [])
    return sorted(o["Key"] for o in got)


def poll(session: Session, org: Org, ing: Ingestion, source: Any) -> watch.PollResult:  # noqa: ANN401
    return watch.poll_source(session, org.scope, source.id, ing, tuning=FAST,
                             triggered_by=org.analyst)  # fmt: skip


def test_s3_pull_goes_through_intake_once_and_is_moved(
    session: Session, org_a: Org, ingestion: Ingestion, s3: Any
) -> None:  # noqa: ANN401
    cid = make_client(session, org_a)
    source = s3_source(session, org_a, ingestion, cid)
    s3.put_object(Bucket=BUCKET, Key="incoming/week1.csv", Body=csv_bytes("s3"))
    r = poll(session, org_a, ingestion, source)
    assert (r.accepted, r.error) == (1, None)
    intake = session.scalars(select(Intake).where(Intake.tenant_id == org_a.tenant.id)).one()
    assert (intake.source, intake.status) == ("s3", "accepted")
    assert keys(s3) == ["incoming/processed/week1.csv"]
    # the same bytes put back: the ledger (etag) and the hash stop a second intake
    s3.put_object(Bucket=BUCKET, Key="incoming/week1-again.csv", Body=csv_bytes("s3"))
    assert poll(session, org_a, ingestion, source).duplicates == 1
    assert len(session.scalars(select(Intake)).all()) == 1


def test_s3_rejected_file_is_moved_with_the_reason(
    session: Session, org_a: Org, ingestion: Ingestion, s3: Any
) -> None:  # noqa: ANN401
    cid = make_client(session, org_a)
    source = s3_source(session, org_a, ingestion, cid)
    s3.put_object(Bucket=BUCKET, Key="incoming/evil.csv", Body=b"MZ\x90\x00" + b"\x00" * 99)
    assert poll(session, org_a, ingestion, source).rejected == 1
    assert keys(s3) == ["incoming/rejected/evil.csv", "incoming/rejected/evil.csv.reason.txt"]
    note = s3.get_object(Bucket=BUCKET, Key="incoming/rejected/evil.csv.reason.txt")["Body"].read()
    assert note.startswith(b"Rejected by intake: evil.csv")


def test_s3_lists_only_the_prefix_not_below_it(
    session: Session, org_a: Org, ingestion: Ingestion, s3: Any
) -> None:  # noqa: ANN401
    cid = make_client(session, org_a)
    source = s3_source(session, org_a, ingestion, cid)
    for key in ("incoming/", "incoming/nested/deep.csv", "elsewhere/other.csv", "incoming.csv",
                "incoming/ok.csv"):  # fmt: skip
        s3.put_object(Bucket=BUCKET, Key=key, Body=csv_bytes(key))
    r = poll(session, org_a, ingestion, source)
    assert r.accepted == 1
    assert keys(s3) == ["elsewhere/other.csv", "incoming.csv", "incoming/",
                        "incoming/nested/deep.csv", "incoming/processed/ok.csv"]  # fmt: skip


def test_s3_names_that_try_to_escape_are_ignored(
    session: Session, org_a: Org, ingestion: Ingestion, s3: Any
) -> None:  # noqa: ANN401
    cid = make_client(session, org_a)
    source = s3_source(session, org_a, ingestion, cid)
    for name in ("..", ".hidden.csv", "a\\b.csv", "tab\tname.csv", "x" * 300 + ".csv"):
        s3.put_object(Bucket=BUCKET, Key=f"incoming/{name}", Body=csv_bytes(name))
    r = poll(session, org_a, ingestion, source)
    assert (r.accepted, r.skipped_unsafe) == (0, 5)
    assert session.scalars(select(SourceObject)).all() == []


def test_s3_credentials_and_bucket_rules(
    session: Session, org_a: Org, ingestion: Ingestion, s3: Any
) -> None:  # noqa: ANN401
    cid = make_client(session, org_a)
    for bad in ({"bucket": "UPPER_case"}, {"bucket": "a"}, {"bucket": "ok-bucket/../x"},
                {"path": "../other/"}, {"path": "a/../../b"}):  # fmt: skip
        with pytest.raises(watch.SourceInvalid):
            s3_source(session, org_a, ingestion, cid, **bad)
    source = s3_source(
        session,
        org_a,
        ingestion,
        cid,
        credentials={"access_key_id": "wrong", "secret_access_key": "x"},
    )
    assert source.credentials_enc and b"wrong" not in bytes(source.credentials_enc)


def test_a_missing_bucket_is_a_list_error(
    session: Session, org_a: Org, ingestion: Ingestion, s3: Any
) -> None:  # noqa: ANN401
    cid = make_client(session, org_a)
    source = s3_source(session, org_a, ingestion, cid, bucket="no-such-bucket")
    assert poll(session, org_a, ingestion, source).error == "list_failed"


# ---------------------------------------------------------------- remote names on SFTP


def test_sftp_ignores_unsafe_names_symlinks_and_directories(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    cid = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, cid, server)
    inbox = server.root / "inbox"
    put(inbox, "good.csv", csv_bytes("good"))
    (inbox / "subdir").mkdir()
    put(inbox / "subdir", "inner.csv", csv_bytes("inner"))
    (server.root / "secret.csv").write_bytes(csv_bytes("secret"))
    (inbox / "link.csv").symlink_to(server.root / "secret.csv")
    server.extra_entries.extend(
        regular(n)
        for n in (
            "../evil.csv",
            "sub/inner.csv",
            "..",
            ".hidden.csv",
            "bad\x01name.csv",
            "back\\slash.csv",
        )
    )
    r = poll(session, org_a, ingestion, source)
    assert (r.accepted, r.skipped_unsafe) == (1, 5)  # ".." is never even a candidate
    assert sorted(p.name for p in server.root.iterdir()) == ["inbox", "secret.csv"]
    assert not (server.root.parent / "evil.csv").exists()
    assert (inbox / "processed" / "good.csv").exists()
    assert (inbox / "subdir" / "inner.csv").exists() and (inbox / "link.csv").is_symlink()
    assert (server.root / "secret.csv").exists()


def test_a_move_can_never_leave_the_source_folder(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    cid = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, cid, server)
    assert source.path == "/inbox"
    for name in ("../escape.csv", "a/b.csv", "..", ".", "", "x\x00y.csv"):
        with pytest.raises(remote.UnsafePath):
            remote.confined("/inbox", remote.PROCESSED, name)
        with pytest.raises(remote.UnsafePath):
            remote.confined_key("incoming/", remote.REJECTED, name)
    assert remote.confined("/inbox", remote.PROCESSED, "ok.csv") == "/inbox/processed/ok.csv"
    assert remote.confined_key("in/", remote.REJECTED, "ok.csv") == "in/rejected/ok.csv"


# ---------------------------------------------------------------- the full pipeline


def _three() -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for entry in MANIFEST["files"]:
        seen.setdefault(Path(entry["path"]).suffix, entry)
    picked = list(seen.values())
    for entry in MANIFEST["files"]:  # top up to three, one per client
        if len(picked) >= 3:
            break
        if entry not in picked and all(entry["client"] != p["client"] for p in picked):
            picked.append(entry)
    return picked[:3]


def test_three_synthetic_files_through_sftp(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    entries = _three()
    assert len(entries) == 3
    cid = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, cid, server)
    for n, entry in enumerate(entries):
        put(server.root / "inbox", Path(entry["path"]).name,
            (SYNTHETIC_DIR / entry["path"]).read_bytes(), mtime=1_700_000_000 + n)  # fmt: skip
    r = poll(session, org_a, ingestion, source)
    assert (r.accepted, r.rejected, r.error) == (3, 0, None)
    _check(session, org_a, entries, "sftp")
    assert sorted(p.name for p in (server.root / "inbox" / "processed").iterdir()) == sorted(
        Path(e["path"]).name for e in entries
    )
    assert [p.name for p in (server.root / "inbox").glob("*.*")] == []


def test_three_synthetic_files_through_s3(
    session: Session, org_a: Org, ingestion: Ingestion, s3: Any
) -> None:  # noqa: ANN401
    entries = _three()
    cid = make_client(session, org_a)
    source = s3_source(session, org_a, ingestion, cid)
    for entry in entries:
        s3.put_object(Bucket=BUCKET, Key=f"incoming/{Path(entry['path']).name}",
                      Body=(SYNTHETIC_DIR / entry["path"]).read_bytes())  # fmt: skip
    r = poll(session, org_a, ingestion, source)
    assert (r.accepted, r.rejected, r.error) == (3, 0, None)
    _check(session, org_a, entries, "s3")
    assert keys(s3) == sorted(f"incoming/processed/{Path(e['path']).name}" for e in entries)


def _check(session: Session, org: Org, entries: list[dict[str, Any]], source: str) -> None:
    intakes = session.scalars(select(Intake).where(Intake.tenant_id == org.tenant.id)).all()
    assert {i.source for i in intakes} == {source} and {i.status for i in intakes} == {"accepted"}
    files = session.scalars(select(ClaimsFile).where(ClaimsFile.tenant_id == org.tenant.id)).all()
    assert {f.status for f in files} == {"masked"}  # masked on arrival (the privacy report)
    assert sorted(f.row_count or 0 for f in files) == sorted(e["rows"] for e in entries)
