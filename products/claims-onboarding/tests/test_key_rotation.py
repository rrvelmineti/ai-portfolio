"""Rotating CLAIMS_FILE_KEYS (ADR 0027): the old key still reads old data, the new key writes new
data, ``rewrap`` moves everything the key wraps under the new key, and then the old key can go."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ai_platform_auth.models import AuditLog
from claims_onboarding.ingestion import __main__ as cli
from claims_onboarding.ingestion.crypto import FileKeys, KeyConfigError
from claims_onboarding.ingestion.pipeline import Ingestion, ingest
from claims_onboarding.ingestion.rewrap import rewrap, scan
from claims_onboarding.ingestion.sources import IncomingFile
from claims_onboarding.ingestion.storage import LocalStore
from claims_onboarding.models import ClaimsFile, FileSource, WebhookSubscription
from claims_onboarding.notify import subscriptions
from claims_onboarding.watch import create_source
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .conftest import TEST_HASH_KEY, Org
from .notify_helpers import SUBSCRIBER_URL
from .test_ingestion_pipeline import CSV, _client, _ingest

OLD = Fernet.generate_key().decode()
NEW = Fernet.generate_key().decode()
World = tuple[Ingestion, ClaimsFile, WebhookSubscription, FileSource]


def keys(*listed: str) -> FileKeys:
    return FileKeys.from_env({"CLAIMS_FILE_KEYS": ",".join(listed)})


def ingestion_with(listed: FileKeys, tmp_path: Path, like: Ingestion) -> Ingestion:
    return Ingestion(store=LocalStore(tmp_path / "store"), file_keys=listed,
                     hash_keys=like.hash_keys)  # fmt: skip


@pytest.fixture
def world(
    session: Session,
    org_a: Org,
    tmp_path: Path,
    ingestion: Ingestion,
    monkeypatch: pytest.MonkeyPatch,
) -> World:
    """Data written under the old key only: a file, a webhook subscriber, a watch folder."""
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "127.0.0.1")  # the test receiver's address
    old = ingestion_with(keys(OLD), tmp_path, ingestion)
    client = _client(session, org_a)
    first = _ingest(session, org_a, client, old)
    assert first.file is not None
    sub, _ = subscriptions.create(session, org_a.scope, org_a.manager, old.file_keys,
                                  name="ops", url=SUBSCRIBER_URL)  # fmt: skip
    source = create_source(session, org_a.scope, org_a.manager, old.file_keys, client, kind="s3",
                           name="drop", bucket="drop-bucket", path="in/",
                           credentials={"access_key_id": "k",
                                        "secret_access_key": "SECRET-1"})  # fmt: skip
    session.commit()
    return old, first.file, sub, source


def test_the_new_key_writes_new_data_and_the_old_key_still_reads_old_data(
    session: Session, org_a: Org, tmp_path: Path, ingestion: Ingestion, world: World
) -> None:
    old, first, _sub, _source = world
    rotated = keys(NEW, OLD)  # the new key first: it encrypts; the old one is kept to read
    assert first.wrapped_key is not None and first.storage_key is not None
    assert rotated.unwrap(first.wrapped_key).decrypt(old.store.get(first.storage_key)) == CSV
    newer = ingestion_with(rotated, tmp_path, ingestion)
    result = ingest(session, org_a.scope, org_a.analyst, first.client_id,
                    IncomingFile("b.csv", CSV + b"C9,Zed,1.00\n", "upload", org_a.analyst.id),
                    newer)  # fmt: skip
    assert result.file is not None and result.file.wrapped_key is not None
    assert keys(NEW).unwrap(result.file.wrapped_key)  # the new file needs only the new key
    with pytest.raises(KeyConfigError):
        keys(NEW).unwrap(first.wrapped_key)  # the old file still needs the old key


def test_rewrap_moves_everything_to_the_new_key_and_the_old_key_can_then_go(
    session: Session, world: World
) -> None:
    old, first, sub, source = world
    rotated = keys(NEW, OLD)
    before = {c.what: (c.total, c.current, c.stale) for c in scan(session, rotated)}
    assert before == {"file data keys": (1, 0, 1), "webhook subscribers": (1, 0, 1),
                      "watch folders": (1, 0, 1)}  # fmt: skip
    assert sum(c.stale for c in rewrap(session, rotated, dry_run=True)) == 3  # a dry run reports
    assert session.scalar(select(ClaimsFile.wrapped_key)) == first.wrapped_key  # ...changes nothing
    assert sum(c.stale for c in rewrap(session, rotated)) == 3
    session.flush()
    assert sum(c.stale for c in scan(session, rotated)) == 0  # nothing left under the old key
    assert sum(c.stale for c in rewrap(session, rotated)) == 0  # safe to run again
    # the old key is no longer needed: everything reads with the new key alone
    only_new = keys(NEW)
    session.refresh(first)
    assert first.wrapped_key is not None and first.storage_key is not None
    assert only_new.unwrap(first.wrapped_key).decrypt(old.store.get(first.storage_key)) == CSV
    row = session.get(WebhookSubscription, sub.id)
    assert row is not None and only_new.unseal(row.credentials_enc)["url"] == SUBSCRIBER_URL
    src = session.get(FileSource, source.id)
    assert src is not None and src.credentials_enc is not None
    assert only_new.unseal(src.credentials_enc)["secret_access_key"] == "SECRET-1"
    assert session.scalars(select(AuditLog).where(AuditLog.action == "claims.keys.rewrapped")).all()


def test_rewrap_refuses_and_changes_nothing_when_a_key_was_already_removed(
    session: Session, world: World
) -> None:
    _old, first, _sub, _source = world
    wrong = keys(NEW)  # the old key is not listed, though old data still needs it
    with pytest.raises(KeyConfigError, match="Nothing was changed"):
        rewrap(session, wrong)
    session.refresh(first)
    assert first.wrapped_key is not None and keys(OLD).unwrap(first.wrapped_key)  # untouched


def test_the_command_checks_then_rewraps_then_reports_the_old_key_removable(
    session_factory: sessionmaker[Session],
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "database_url", lambda: "postgresql://unused")
    monkeypatch.setattr(cli, "get_engine", lambda _url: SimpleNamespace(dispose=lambda: None))
    monkeypatch.setattr(cli, "make_session_factory", lambda _engine: session_factory)
    monkeypatch.setenv("CLAIMS_HASH_KEYS", TEST_HASH_KEY)

    def run(listed: str, *args: str) -> tuple[int, str]:
        monkeypatch.setenv("CLAIMS_FILE_KEYS", listed)
        code = cli.main(["rewrap", *args])
        return code, capsys.readouterr().out

    code, out = run(f"{NEW},{OLD}", "--check")
    assert code == 1 and "old keys still needed" in out
    code, out = run(f"{NEW},{OLD}", "--dry-run")
    assert code == 0 and "would rewrap 3" in out
    code, out = run(f"{NEW},{OLD}")
    assert code == 0 and "rewrapped 3 value(s); old keys can now be removed" in out
    code, out = run(f"{NEW},{OLD}", "--check")
    assert code == 0 and "old keys can be removed" in out
    code, _ = run(NEW, "--check")  # the old key gone: everything still reads
    assert code == 0
    code, out = run(OLD)  # the wrong key: a clear error, exit 1
    assert code == 1 and "Nothing was changed" in out


def test_the_command_rejects_unknown_options(capsys: pytest.CaptureFixture[str]) -> None:
    bad: Callable[[], Any] = lambda: cli.main(["rewrap", "--force"])  # noqa: E731
    assert bad() == 2 and "usage:" in capsys.readouterr().err
