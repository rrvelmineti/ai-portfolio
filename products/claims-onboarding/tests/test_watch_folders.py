"""Watch folders (Phase 3b; ADR 0016): SFTP sources through the normal intake, idempotency,
host-key pinning, partial files, rejected files, credentials, tenants and roles."""

from __future__ import annotations

import io
import shutil
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import paramiko
import pytest
from ai_platform_auth.models import AuditLog
from claims_onboarding import watch
from claims_onboarding.ingestion.crypto import FileKeys
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.ingestion.safety import Limits
from claims_onboarding.models import ClaimsFile, FileSource, Intake, SourceObject
from sqlalchemy import URL, func, select
from sqlalchemy.orm import Session, sessionmaker

from .conftest import TEST_FILE_KEY, TEST_HASH_KEY, Org
from .sftp_fake import FakeSftpServer, key_line
from .watch_helpers import FAST, csv_bytes, make_client, make_source, put


@pytest.fixture(autouse=True)
def local_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake server is on 127.0.0.1: allowed here, refused everywhere else (see the
    netguard tests)."""
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "127.0.0.1")


@pytest.fixture
def server(tmp_path: Path) -> Iterator[FakeSftpServer]:
    (tmp_path / "sftp" / "inbox").mkdir(parents=True)
    with FakeSftpServer(tmp_path / "sftp") as s:
        yield s


def inbox(server: FakeSftpServer) -> Path:
    return server.root / "inbox"


def count(session: Session, model: Any, org: Org) -> int:
    return int(
        session.scalar(
            select(func.count()).select_from(model).where(model.tenant_id == org.tenant.id)
        )
        or 0
    )


def poll(session: Session, org: Org, ing: Ingestion, source: FileSource,
         tuning: watch.Tuning = FAST) -> watch.PollResult:  # fmt: skip
    return watch.poll_source(session, org.scope, source.id, ing, tuning=tuning,
                             triggered_by=org.analyst)  # fmt: skip


def test_a_pulled_file_goes_through_intake_once_and_is_moved(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    client_id = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, client_id, server)
    put(inbox(server), "week1.csv", csv_bytes("a"))

    r = poll(session, org_a, ingestion, source)
    assert (r.accepted, r.rejected, r.error, r.tracked_only) == (1, 0, None, 0)
    intake = session.scalars(select(Intake).where(Intake.tenant_id == org_a.tenant.id)).one()
    assert (intake.source, intake.status, intake.filename) == ("sftp", "accepted", "week1.csv")
    file = session.scalars(select(ClaimsFile).where(ClaimsFile.tenant_id == org_a.tenant.id)).one()
    assert (file.status, file.row_count, file.intake_id) == ("received", 5, intake.id)
    poller = watch.poller_user(session, org_a.tenant.id)
    assert intake.received_by == poller.id and poller.is_active is False
    assert not (inbox(server) / "week1.csv").exists()
    assert (inbox(server) / "processed" / "week1.csv").read_bytes() == csv_bytes("a")
    row = session.scalars(
        select(SourceObject).where(SourceObject.tenant_id == org_a.tenant.id)
    ).one()
    assert (row.outcome, row.intake_id, row.note) == ("accepted", intake.id, None)
    assert row.moved_to == "/inbox/processed/week1.csv" and len(row.sha256 or "") == 64
    session.refresh(source)
    assert source.last_error is None and source.last_polled_at is not None
    assert source.polling_since is None  # the claim was released


def test_the_same_file_twice_is_one_intake_even_after_a_restart(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    client_id = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, client_id, server)
    put(inbox(server), "week1.csv", csv_bytes("a"))
    assert poll(session, org_a, ingestion, source).accepted == 1

    # the client puts the very same file (same path, size and modification time) back: seen
    shutil.copy2(inbox(server) / "processed" / "week1.csv", inbox(server) / "week1.csv")
    r = poll(session, org_a, ingestion, source)
    assert (r.accepted, r.already_seen, r.duplicates) == (0, 1, 0)
    assert (inbox(server) / "week1.csv").exists()  # left alone: it was handled already

    # the same bytes under another name and time: a duplicate, never a second intake
    put(inbox(server), "week1-again.csv", csv_bytes("a"), mtime=1_700_000_500)
    r = poll(session, org_a, ingestion, source)
    assert (r.accepted, r.duplicates) == (0, 1)
    assert (inbox(server) / "processed" / "week1-again.csv").exists()

    # a "restart" is just a new poll: the ledger is in the database
    r = poll(
        session,
        org_a,
        ingestion,
        source,
        tuning=watch.Tuning(settle_s=0, attempts=1, sleep=lambda _s: None),
    )
    assert (r.accepted, r.rejected, r.duplicates) == (0, 0, 0)
    assert count(session, Intake, org_a) == 1 and count(session, ClaimsFile, org_a) == 1
    assert count(session, SourceObject, org_a) == 2


# ---------------------------------------------------------------- host keys and authentication


def test_a_changed_host_key_is_refused_before_any_password_is_sent(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    client_id = make_client(session, org_a)
    pinned = key_line(paramiko.ECDSAKey.generate())  # not the key this server presents
    source = make_source(session, org_a, ingestion, client_id, server, host_key=pinned)
    put(inbox(server), "week1.csv", csv_bytes("a"))
    r = poll(session, org_a, ingestion, source)
    assert (r.error, r.accepted) == ("host_key_mismatch", 0)
    assert server.password_attempts == 0 and server.key_attempts == 0  # nothing was sent
    assert (inbox(server) / "week1.csv").exists() and count(session, Intake, org_a) == 0
    session.refresh(source)
    assert source.last_error == "host_key_mismatch" and source.polling_since is None
    assert _audit_actions(session, org_a, "claims.source.poll_failed") == 1
    # the right key works again: nothing was learned or changed by the failure
    source.host_key = server.host_key_line
    session.commit()
    assert poll(session, org_a, ingestion, source).accepted == 1


def test_a_source_needs_a_valid_pinned_host_key(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    client_id = make_client(session, org_a)
    for bad in (None, "", "ssh-ed25519", "ssh-ed25519 not-base64!", "ssh-dss AAAA",
                "ssh-ed25519 AAAA"):  # fmt: skip
        with pytest.raises(watch.SourceInvalid):
            make_source(session, org_a, ingestion, client_id, server, host_key=bad)
    # the key's type must match its data
    line = server.host_key_line.replace("ecdsa-sha2-nistp256", "ssh-ed25519", 1)
    with pytest.raises(watch.SourceInvalid, match="type"):
        make_source(session, org_a, ingestion, client_id, server, host_key=line)
    assert count(session, FileSource, org_a) == 0


def test_a_wrong_password_is_reported_by_code_only(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    client_id = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, client_id, server,
                         credentials={"password": "not-the-password"})  # fmt: skip
    r = poll(session, org_a, ingestion, source)
    assert r.error == "auth_failed" and server.password_attempts == 1
    session.refresh(source)
    assert source.last_error == "auth_failed"


def test_key_authentication(
    session: Session, org_a: Org, ingestion: Ingestion, tmp_path: Path
) -> None:
    (tmp_path / "k" / "inbox").mkdir(parents=True)
    client_key = paramiko.ECDSAKey.generate()
    pem = io.StringIO()
    client_key.write_private_key(pem)
    with FakeSftpServer(tmp_path / "k", authorized_key=client_key) as server:
        client_id = make_client(session, org_a)
        source = make_source(session, org_a, ingestion, client_id, server,
                             credentials={"private_key": pem.getvalue()})  # fmt: skip
        put(inbox(server), "week1.csv", csv_bytes("k"))
        r = poll(session, org_a, ingestion, source)
        assert (r.accepted, r.error) == (1, None) and server.key_attempts == 1
        assert server.password_attempts == 0


# ---------------------------------------------------------------- partial, rejected, tracked


def test_a_file_still_being_written_is_skipped_until_it_settles(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    client_id = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, client_id, server)
    growing = put(inbox(server), "week1.csv", csv_bytes("a", rows=3))
    done = put(inbox(server), "week2.csv", csv_bytes("b"))

    def still_writing(seconds: float) -> None:  # runs between the two listings
        if seconds == 7:
            with growing.open("ab") as handle:
                handle.write(b"Z-9,M9999,2025-01-09,99.00\n")

    r = poll(session, org_a, ingestion, source,
             tuning=watch.Tuning(settle_s=7, attempts=1, sleep=still_writing))  # fmt: skip
    assert (r.accepted, r.skipped_partial) == (1, 1)
    assert growing.exists() and (inbox(server) / "processed" / "week2.csv").exists()
    assert done.exists() is False
    assert count(session, SourceObject, org_a) == 1  # the partial file isn't ledgered
    # next run it hasn't changed across the two listings: taken
    r = poll(session, org_a, ingestion, source)
    assert (r.accepted, r.skipped_partial) == (1, 0)
    assert (inbox(server) / "processed" / "week1.csv").exists()


def test_a_rejected_file_is_moved_with_the_reason(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    client_id = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, client_id, server)
    put(inbox(server), "report.csv", b"MZ\x90\x00" + b"\x00" * 200)  # an executable, not data
    r = poll(session, org_a, ingestion, source)
    assert (r.accepted, r.rejected, r.error, r.tracked_only) == (0, 1, None, 0)
    intake = session.scalars(select(Intake).where(Intake.tenant_id == org_a.tenant.id)).one()
    assert (intake.source, intake.status) == ("sftp", "rejected") and intake.reasons
    moved = inbox(server) / "rejected"
    assert (moved / "report.csv").exists() and not (inbox(server) / "report.csv").exists()
    note = (moved / "report.csv.reason.txt").read_text()
    assert note.startswith("Rejected by intake: report.csv")
    assert all(reason in note for reason in intake.reasons)
    assert count(session, ClaimsFile, org_a) == 0  # a rejected file never enters the machine
    row = session.scalars(
        select(SourceObject).where(SourceObject.tenant_id == org_a.tenant.id)
    ).one()
    assert (row.outcome, row.intake_id) == ("rejected", intake.id)
    # an identical file under another name is not a second rejection
    put(inbox(server), "report-again.csv", b"MZ\x90\x00" + b"\x00" * 200, mtime=1_700_000_900)
    assert poll(session, org_a, ingestion, source).duplicates == 1
    assert count(session, Intake, org_a) == 1


def test_when_moving_is_not_allowed_the_file_is_just_tracked(
    session: Session, org_a: Org, ingestion: Ingestion, tmp_path: Path
) -> None:
    (tmp_path / "ro" / "inbox").mkdir(parents=True)
    with FakeSftpServer(tmp_path / "ro", deny_moves=True) as server:
        client_id = make_client(session, org_a)
        source = make_source(session, org_a, ingestion, client_id, server)
        put(inbox(server), "week1.csv", csv_bytes("a"))
        r = poll(session, org_a, ingestion, source)
        assert (r.accepted, r.tracked_only, r.error) == (1, 1, None)
        assert (inbox(server) / "week1.csv").exists()  # still there
        row = session.scalars(select(SourceObject).where(
            SourceObject.tenant_id == org_a.tenant.id)).one()  # fmt: skip
        assert row.moved_to is None and (row.note or "").startswith("tracked only")
        # and never ingested again
        r = poll(session, org_a, ingestion, source)
        assert (r.accepted, r.already_seen, r.tracked_only) == (0, 1, 0)
        assert count(session, Intake, org_a) == 1


def test_a_move_that_didnt_happen_is_retried_on_the_next_run(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    """The intake committed but the process stopped before the file was moved."""
    client_id = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, client_id, server)
    put(inbox(server), "week1.csv", csv_bytes("a"))
    assert poll(session, org_a, ingestion, source).accepted == 1
    row = session.scalars(
        select(SourceObject).where(SourceObject.tenant_id == org_a.tenant.id)
    ).one()
    shutil.move(inbox(server) / "processed" / "week1.csv", inbox(server) / "week1.csv")
    row.moved_to = row.note = None  # as if the move never happened
    session.commit()
    r = poll(session, org_a, ingestion, source)
    assert (r.accepted, r.already_seen, r.retried_moves) == (0, 1, 1)
    assert (inbox(server) / "processed" / "week1.csv").exists()
    session.refresh(row)
    assert row.moved_to == "/inbox/processed/week1.csv" and count(session, Intake, org_a) == 1


def test_a_file_over_the_size_limit_is_never_downloaded(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    small = replace(ingestion, limits=Limits(max_bytes=300))
    client_id = make_client(session, org_a)
    source = make_source(session, org_a, small, client_id, server)
    put(inbox(server), "big.csv", csv_bytes("big", rows=100))
    r = poll(session, org_a, small, source)
    assert (r.accepted, r.rejected) == (0, 1)
    assert (
        "larger than the 300 byte limit"
        in (inbox(server) / "rejected" / "big.csv.reason.txt").read_text()
    )
    row = session.scalars(
        select(SourceObject).where(SourceObject.tenant_id == org_a.tenant.id)
    ).one()
    assert (row.outcome, row.sha256, row.intake_id) == ("rejected", None, None)
    assert count(session, Intake, org_a) == 0


def test_a_run_takes_at_most_the_file_limit(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    client_id = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, client_id, server)
    for n in range(3):
        put(inbox(server), f"week{n}.csv", csv_bytes(str(n)), mtime=1_700_000_000 + n)
    tuning = watch.Tuning(settle_s=0, attempts=1, max_files=2, sleep=lambda _s: None)
    r = poll(session, org_a, ingestion, source, tuning=tuning)
    assert (r.accepted, r.limited) == (2, True)
    r = poll(session, org_a, ingestion, source, tuning=tuning)
    assert (r.accepted, r.limited) == (1, False)


# ---------------------------------------------------------------- failures, retries, claims


def test_connecting_retries_with_backoff(
    session: Session, org_a: Org, ingestion: Ingestion, tmp_path: Path
) -> None:
    (tmp_path / "flaky" / "inbox").mkdir(parents=True)
    with FakeSftpServer(tmp_path / "flaky", drop_first=2) as server:
        client_id = make_client(session, org_a)
        source = make_source(session, org_a, ingestion, client_id, server)
        put(inbox(server), "week1.csv", csv_bytes("a"))
        waits: list[float] = []
        tuning = watch.Tuning(settle_s=0, timeout_s=5, attempts=3, retry_delay=0.5,
                              sleep=waits.append)  # fmt: skip
        r = poll(session, org_a, ingestion, source, tuning=tuning)
        assert (r.accepted, r.error) == (1, None)
        assert [w for w in waits if w > 0] == [0.5, 1.0]  # doubled each time
        assert server.connections == 3


def test_a_server_that_never_answers_times_out(
    session: Session, org_a: Org, ingestion: Ingestion, tmp_path: Path
) -> None:
    (tmp_path / "mute" / "inbox").mkdir(parents=True)
    with FakeSftpServer(tmp_path / "mute", silent=True) as server:
        client_id = make_client(session, org_a)
        source = make_source(session, org_a, ingestion, client_id, server)
        started = time.monotonic()
        r = poll(
            session,
            org_a,
            ingestion,
            source,
            tuning=watch.Tuning(settle_s=0, timeout_s=0.6, attempts=1, sleep=lambda _s: None),
        )
        assert r.error == "connect_failed" and time.monotonic() - started < 4


def test_a_missing_folder_is_a_list_error_not_a_crash(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    client_id = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, client_id, server, path="/no-such-folder")
    assert poll(session, org_a, ingestion, source).error == "list_failed"


def test_two_polls_at_once_one_runs_and_a_dead_claim_expires(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    client_id = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, client_id, server)
    put(inbox(server), "week1.csv", csv_bytes("a"))
    now = datetime.now(UTC)
    source.polling_since = now - timedelta(minutes=2)  # another poll is running
    session.commit()
    r = poll(session, org_a, ingestion, source)
    assert (r.busy, r.accepted) == (True, 0) and (inbox(server) / "week1.csv").exists()
    source.polling_since = now - timedelta(minutes=watch.CLAIM_MINUTES + 1)  # it died
    session.commit()
    r = poll(session, org_a, ingestion, source)
    assert (r.busy, r.accepted) == (False, 1)


def test_unreadable_credentials_are_reported_as_such(
    session: Session, org_a: Org, ingestion: Ingestion, server: FakeSftpServer
) -> None:
    client_id = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, client_id, server)
    other_keys = FileKeys.from_env({"CLAIMS_FILE_KEYS": "a-completely-different-key-" + "x" * 30})
    r = watch.poll_source(session, org_a.scope, source.id, replace(ingestion, file_keys=other_keys),
                          tuning=FAST)  # fmt: skip
    assert r.error == "credentials_unreadable" and server.connections == 0


def test_the_poll_command_polls_due_sources_across_tenants(
    session: Session, org_a: Org, org_b: Org, ingestion: Ingestion, server: FakeSftpServer,
    session_factory: sessionmaker[Session],
) -> None:  # fmt: skip
    ca, cb = make_client(session, org_a), make_client(session, org_b)
    sa = make_source(session, org_a, ingestion, ca, server)
    sb = make_source(session, org_b, ingestion, cb, server)
    off = make_source(session, org_a, ingestion, ca, server, name="off", enabled=False)
    put(inbox(server), "week1.csv", csv_bytes("a"))
    results = watch.poll_due(session_factory, ingestion, tuning=FAST)
    assert {r.source_id for r in results} == {sa.id, sb.id} and off.id not in {
        r.source_id for r in results}  # disabled sources are skipped  # fmt: skip
    # the file goes to whichever tenant polled first: one intake in total, not two
    session.expire_all()
    assert sum(r.accepted for r in results) == 1
    # polled a moment ago, so not due again for 15 minutes; a named source is polled anyway
    assert watch.poll_due(session_factory, ingestion, tuning=FAST) == []
    assert [r.source_id for r in watch.poll_due(session_factory, ingestion, only=sa.id,
                                                tuning=FAST)] == [sa.id]  # fmt: skip
    later = datetime.now(UTC) + timedelta(minutes=16)
    assert len(watch.poll_due(session_factory, ingestion, tuning=FAST, now=later)) == 2


def test_the_cli_polls_and_reports_without_secrets(
    session: Session,
    org_a: Org,
    ingestion: Ingestion,
    server: FakeSftpServer,
    db_url: URL,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from claims_onboarding.ingestion.__main__ import main

    client_id = make_client(session, org_a)
    source = make_source(session, org_a, ingestion, client_id, server)
    put(inbox(server), "week1.csv", csv_bytes("a"))
    session.commit()
    import claims_onboarding.ingestion.__main__ as cli

    class _Engine:
        def dispose(self) -> None:
            pass

    # the test's data lives in an uncommitted transaction: hand the command that session
    monkeypatch.setenv("DATABASE_URL", db_url.render_as_string(hide_password=False))
    monkeypatch.setattr(cli, "get_engine", lambda _url: _Engine())
    monkeypatch.setattr(cli, "make_session_factory", lambda _engine: session_factory)
    monkeypatch.setenv("CLAIMS_FILE_KEYS", TEST_FILE_KEY)
    monkeypatch.setenv("CLAIMS_HASH_KEYS", TEST_HASH_KEY)
    monkeypatch.setenv("CLAIMS_STORAGE_DIR", str(inbox(server).parent / "store"))
    monkeypatch.setenv("CLAIMS_POLL_SETTLE_SECONDS", "0")
    assert main(["poll", "--source", str(source.id)]) == 0
    out = capsys.readouterr().out
    assert f"source {source.id}: accepted=1" in out and server.password not in out
    assert main(["poll", "--source", "not-a-uuid"]) == 2
    assert main(["poll", "--bogus"]) == 2 and main([]) == 2
    assert "usage" in capsys.readouterr().err
    assert main(["poll"]) == 0 and "no watch folders due" in capsys.readouterr().out


def _audit_actions(session: Session, org: Org, action: str) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.tenant_id == org.tenant.id, AuditLog.action == action)
        )
        or 0
    )
