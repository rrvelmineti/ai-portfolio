"""The audit log is tamper-evident (ADR 0027): every row is chained by a trigger, and an edited or
deleted row is found by ``verify``. Real Postgres; tampering is done the way an owner or a
superuser could (the append-only trigger switched off), which is exactly what must be detected."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from ai_platform_auth import audit_chain
from ai_platform_auth.audit import audit
from ai_platform_auth.models import AuditLog
from sqlalchemy import Connection, Engine, insert, text
from sqlalchemy.orm import Session, sessionmaker


def _log(session: Session, tenant: uuid.UUID | None, action: str, **kw: Any) -> None:  # noqa: ANN401
    audit(session, action, tenant_id=tenant, user_id=None, details=kw)


def _rows(connection: Connection, tenant: uuid.UUID | None) -> list[Any]:
    key = tenant or audit_chain.PLATFORM_CHAIN
    return list(connection.execute(
        text("SELECT id, chain_seq, prev_hash, hash, details FROM auth.audit_log "
             "WHERE chain_key = :k ORDER BY chain_seq"), {"k": key}))  # fmt: skip


def _verify(session: Session, tenant: uuid.UUID | None) -> audit_chain.ChainResult:
    (result,) = audit_chain.verify(session, tenant or audit_chain.PLATFORM_CHAIN)
    return result


def _tamper(connection: Connection) -> None:
    """What an owner or superuser can do: switch the append-only trigger off (rolled back with
    the test's transaction)."""
    connection.execute(
        text("ALTER TABLE auth.audit_log DISABLE TRIGGER audit_log_no_update_delete")
    )


@pytest.fixture
def chain(session: Session) -> uuid.UUID:
    """A tenant with five audit rows."""
    tenant = uuid.uuid4()
    for i in range(5):
        _log(session, tenant, f"test.event{i}", n=i)
    session.flush()
    return tenant


def test_every_insert_is_chained_per_tenant_by_the_trigger(
    session: Session, connection: Connection, chain: uuid.UUID
) -> None:
    other, platform = uuid.uuid4(), None
    _log(session, other, "test.other")
    _log(session, platform, "test.platform")
    session.flush()
    rows = _rows(connection, chain)
    assert [r.chain_seq for r in rows] == [1, 2, 3, 4, 5]
    assert rows[0].prev_hash == "" and all(len(r.hash) == 64 for r in rows)
    assert all(rows[i].prev_hash == rows[i - 1].hash for i in range(1, 5))  # each links to the last
    assert [r.chain_seq for r in _rows(connection, other)] == [1]  # chains are per tenant
    assert _rows(connection, platform)[-1].chain_seq >= 1  # platform events have their own
    for t in (chain, other, platform):
        result = _verify(session, t)
        assert result.ok and result.problem is None and result.checked >= 1
    head = connection.execute(
        text("SELECT last_seq, last_hash FROM auth.audit_chain_head WHERE chain_key = :k"),
        {"k": chain}).one()  # fmt: skip
    assert (head.last_seq, head.last_hash) == (5, rows[-1].hash)


def test_an_edited_row_is_reported_with_its_id(
    session: Session, connection: Connection, chain: uuid.UUID
) -> None:
    rows = _rows(connection, chain)
    _tamper(connection)
    connection.execute(
        text("UPDATE auth.audit_log SET details = '{\"n\": 99}' WHERE id = :i"),
        {"i": rows[2].id})  # fmt: skip
    result = _verify(session, chain)
    assert not result.ok and result.first_bad_id == rows[2].id
    assert "edited" in (result.problem or "")


def test_a_row_rewritten_with_its_own_hash_still_breaks_the_next_link(
    session: Session, connection: Connection, chain: uuid.UUID
) -> None:
    rows = _rows(connection, chain)
    _tamper(connection)
    connection.execute(
        text("UPDATE auth.audit_log l SET details = '{\"n\": 99}' WHERE l.id = :i"),
        {"i": rows[1].id},
    )
    connection.execute(text(  # the forger recomputes that one row's hash...
        "UPDATE auth.audit_log l SET hash = auth.audit_row_hash(l.prev_hash, l) WHERE l.id = :i"),
        {"i": rows[1].id})  # fmt: skip
    result = _verify(session, chain)  # ...but the next row still points at the old hash
    assert not result.ok and result.first_bad_id == rows[2].id
    assert "link broken" in (result.problem or "")


def test_a_deleted_middle_row_is_reported(
    session: Session, connection: Connection, chain: uuid.UUID
) -> None:
    rows = _rows(connection, chain)
    _tamper(connection)
    connection.execute(text("DELETE FROM auth.audit_log WHERE id = :i"), {"i": rows[2].id})
    result = _verify(session, chain)
    assert not result.ok and result.first_bad_id == rows[3].id
    assert "missing" in (result.problem or "")


def test_deleted_newest_rows_are_reported_through_the_head(
    session: Session, connection: Connection, chain: uuid.UUID
) -> None:
    rows = _rows(connection, chain)
    _tamper(connection)
    connection.execute(text("DELETE FROM auth.audit_log WHERE id = ANY(:ids)"),
                       {"ids": [rows[3].id, rows[4].id]})  # fmt: skip
    result = _verify(session, chain)
    assert not result.ok and result.first_bad_id == rows[4].id
    assert "newest rows are missing" in (result.problem or "")


def test_a_chain_whose_head_was_removed_is_reported(
    session: Session, connection: Connection, chain: uuid.UUID
) -> None:
    connection.execute(text("DELETE FROM auth.audit_chain_head WHERE chain_key = :k"),
                       {"k": chain})  # fmt: skip
    result = _verify(session, chain)
    assert not result.ok and "head is missing" in (result.problem or "")


def test_the_retention_prune_leaves_an_anchor_and_the_chain_still_verifies(
    session: Session, connection: Connection
) -> None:
    tenant = uuid.uuid4()
    old = datetime.now(UTC) - timedelta(days=10)
    for i in range(3):  # three rows older than the retention window...
        connection.execute(
            insert(AuditLog).values(
                tenant_id=tenant, action=f"test.old{i}", details={"i": i}, created_at=old
            )
        )
    for i in range(3):  # ...then three recent ones
        _log(session, tenant, f"test.new{i}", i=i)
    session.flush()
    before = _rows(connection, tenant)
    assert len(before) == 6 and _verify(session, tenant).ok
    connection.execute(text("SET LOCAL ai_portfolio.audit_retention = 'on'"))
    pruned = connection.execute(text(
        "DELETE FROM auth.audit_log WHERE chain_key = :k "
        "AND created_at < now() - interval '7 days'"),
        {"k": tenant}).rowcount  # fmt: skip
    connection.execute(text("SET LOCAL ai_portfolio.audit_retention = 'off'"))
    assert pruned == 3
    anchor = connection.execute(
        text("SELECT pruned_through_seq, pruned_hash FROM auth.audit_chain_anchor "
             "WHERE chain_key = :k"), {"k": tenant}).one()  # fmt: skip
    assert (anchor.pruned_through_seq, anchor.pruned_hash) == (3, before[2].hash)
    after = _verify(session, tenant)
    assert after.ok and after.checked == 3  # verifies from the anchor after a prune
    # tampering with what was kept is still found
    kept = _rows(connection, tenant)
    _tamper(connection)
    connection.execute(text("UPDATE auth.audit_log SET action = 'x' WHERE id = :i"),
                       {"i": kept[1].id})  # fmt: skip
    broken = _verify(session, tenant)
    assert not broken.ok and broken.first_bad_id == kept[1].id


def test_published_heads_catch_a_chain_that_was_rewritten_consistently(
    session: Session, connection: Connection, chain: uuid.UUID
) -> None:
    published = audit_chain.heads(audit_chain.verify(session, chain))
    assert published[str(chain)]["seq"] == 5
    _log(session, chain, "test.later")
    session.flush()
    assert audit_chain.check_published(session, published) == []  # still in the chain
    # an owner rewrites the *whole* chain consistently: verify() alone cannot tell, the head
    # published earlier can
    _tamper(connection)
    connection.execute(text("ALTER TABLE auth.audit_log DISABLE TRIGGER audit_chain_insert"))
    rows = _rows(connection, chain)
    prev = ""
    for r in rows:
        connection.execute(text(
            "UPDATE auth.audit_log l SET details = '{\"forged\": true}', prev_hash = :p "
            "WHERE l.id = :i"), {"p": prev, "i": r.id})  # fmt: skip
        prev = connection.execute(text(
            "UPDATE auth.audit_log l SET hash = auth.audit_row_hash(l.prev_hash, l) "
            "WHERE l.id = :i RETURNING hash"), {"i": r.id}).scalar_one()  # fmt: skip
    connection.execute(text(
        "UPDATE auth.audit_chain_head SET last_hash = :h WHERE chain_key = :k"),
        {"h": prev, "k": chain})  # fmt: skip
    assert _verify(session, chain).ok  # a perfect forgery as far as the chain goes
    problems = audit_chain.check_published(session, published)
    assert problems and "different hash" in problems[0]


def test_concurrent_writers_keep_one_unbroken_chain(engine: Engine) -> None:
    """Four writers on one tenant, committing for real: the per-chain lock gives each row the
    next position, so the chain has no gaps and no forks."""
    tenant = uuid.uuid4()
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    errors: list[BaseException] = []

    def writer(n: int) -> None:
        try:
            for i in range(15):
                with factory() as s:
                    _log(s, tenant, f"test.concurrent{n}", i=i)
                    s.commit()
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    with factory() as s:
        result = _verify(s, tenant)
        seqs = (
            s.execute(
                text(
                    "SELECT chain_seq FROM auth.audit_log WHERE chain_key = :k ORDER BY chain_seq"
                ),
                {"k": tenant},
            )
            .scalars()
            .all()
        )
    assert result.ok and result.checked == 60 and seqs == list(range(1, 61))


def test_the_command_verifies_and_writes_and_checks_published_heads(
    engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_URL", engine.url.render_as_string(hide_password=False))
    heads = tmp_path / "heads.json"
    assert audit_chain.main(["verify", "--write-heads", str(heads)]) == 0
    assert "OK" in capsys.readouterr().out
    published = json.loads(heads.read_text("utf-8"))
    assert published and all({"seq", "hash"} <= set(v) for v in published.values())
    assert audit_chain.main(["verify", "--expect-heads", str(heads)]) == 0
    chain = next(iter(published))
    published[chain]["hash"] = "0" * 64  # a published head that is not in the chain
    heads.write_text(json.dumps(published), "utf-8")
    assert audit_chain.main(["verify", "--expect-heads", str(heads)]) == 1
    assert "different hash" in capsys.readouterr().out
