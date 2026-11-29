"""The local demo's watch folder: client 1's SFTP source, seeded with one waiting file,
and pulled through the normal intake by "Poll now"."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import boto3
import pytest
from ai_platform_auth import Role
from claims_onboarding import service, watch
from claims_onboarding.demo_watch import (
    FOLDER,
    SOURCE_NAME,
    SftpTarget,
    ensure_drop_bucket,
    seed_watch_folder,
)
from claims_onboarding.ingestion.netguard import SourceHostRefused
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.models import FileSource, Intake
from claims_onboarding.synthetic.profiles import CLIENTS
from moto import mock_aws
from sqlalchemy import select
from sqlalchemy.orm import Session

from .conftest import Org, make_user
from .sftp_fake import FakeSftpServer
from .watch_helpers import FAST


@pytest.fixture(autouse=True)
def local_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "127.0.0.1")


@pytest.fixture
def server(tmp_path: Path) -> Iterator[FakeSftpServer]:
    (tmp_path / "sftp" / FOLDER.lstrip("/")).mkdir(parents=True)
    with FakeSftpServer(tmp_path / "sftp") as s:
        yield s


def _target(server: FakeSftpServer) -> SftpTarget:
    return SftpTarget("127.0.0.1", server.port, server.username, server.password)


def test_seed_then_poll_now_pulls_the_waiting_file(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    make_user(session, org_a.tenant, "demo-admin", Role.ADMIN)
    profile = next(c for c in CLIENTS if c.number == 1)
    client = service.create_client(session, org_a.scope, org_a.manager, code=profile.code, name="N")
    session.commit()
    folder = server.root / FOLDER.lstrip("/")
    (folder / "processed").mkdir()
    (folder / "processed" / "stale.csv").write_bytes(b"left over from an earlier run")
    (folder / "old.csv").write_bytes(b"x")

    first = seed_watch_folder(session, ingestion, _target(server), tenant_slug=org_a.tenant.slug)
    session.commit()
    assert "is waiting on 127.0.0.1" in first["watch_folder"]
    source = session.scalars(select(FileSource).where(FileSource.client_id == client.id)).one()
    assert (source.name, source.kind, source.host_key) == (
        SOURCE_NAME, "sftp", server.host_key_line)  # fmt: skip
    waiting = [p.name for p in folder.iterdir() if p.is_file()]
    assert list((folder / "processed").iterdir()) == []  # earlier pulls cleared
    assert len(waiting) == 1 and waiting[0].endswith(".csv") and waiting[0] != "old.csv"

    # a second run leaves it alone (no re-offered file, no second source)
    again = seed_watch_folder(session, ingestion, _target(server), tenant_slug=org_a.tenant.slug)
    assert again == {"watch_folder": "already seeded"}
    assert len(session.scalars(select(FileSource)).all()) == 1

    admin_like = org_a.analyst
    result = watch.poll_source(session, org_a.scope, source.id, ingestion, tuning=FAST,
                               triggered_by=admin_like)  # fmt: skip
    assert (result.accepted, result.error) == (1, None)
    intake = session.scalars(select(Intake).where(Intake.tenant_id == org_a.tenant.id)).one()
    assert (intake.source, intake.status) == ("sftp", "accepted")


def test_a_changed_demo_server_key_is_refused(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    from claims_onboarding.demo_watch import stage_waiting_file

    with pytest.raises(watch.SourceInvalid, match="host key changed"):
        stage_waiting_file(_target(server), "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA", "a.csv", b"x")
    assert server.password_attempts == 0


ENDPOINT = "https://s3.us-east-1.amazonaws.com"


def test_ensure_drop_bucket_creates_once_and_only_on_allowed_endpoints() -> None:
    with mock_aws():
        assert ensure_drop_bucket(ENDPOINT, "claims-drop", "testing", "testing") == (
            "bucket claims-drop created"
        )
        names = [
            b["Name"] for b in boto3.client("s3", region_name="us-east-1").list_buckets()["Buckets"]
        ]
        assert names == ["claims-drop"]
        # idempotent: the second run finds it
        assert ensure_drop_bucket(ENDPOINT, "claims-drop", "testing", "testing") == (
            "bucket claims-drop exists"
        )
        # the same checks as a real source: no metadata endpoint, no odd bucket names
        with pytest.raises(SourceHostRefused):
            ensure_drop_bucket("http://169.254.169.254", "claims-drop", "testing", "testing")
        with pytest.raises(ValueError, match="bucket"):
            ensure_drop_bucket(ENDPOINT, "../x", "testing", "testing")
