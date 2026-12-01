"""A recorded local drill of outage and recovery (QA, ADR 0027).

    uv run python scripts/recovery_drill.py [--write docs/recovery-drill.md]

Needs a local Postgres (``TEST_DATABASE_URL``, as the tests; a scratch database is created and
dropped). It then:

1. takes the webhook receiver down and shows the outbox retrying with a growing delay;
2. brings it back and shows the outbox drain, each event once, then the same event resent after a
   lost answer and acted on once;
3. makes the model provider unavailable for a mapping run and shows what is recorded and what the
   Exceptions screen would tell the person, with the manual path.

Nothing here touches a live service. The transcript is plain text (markdown with a code block).
"""

from __future__ import annotations

import argparse
import socket
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import uvicorn
from ai_platform_auth import Role, TenantScope
from ai_platform_auth.db import migrate as migrate_auth
from ai_platform_auth.models import Tenant, User
from ai_platform_auth.passwords import hash_password
from ai_platform_common.context import request_context
from ai_platform_common.testing import temporary_database, test_database_admin_url
from ai_platform_gateway import GatewayError
from ai_platform_guardrails.db import migrate as migrate_guardrails
from ai_platform_observability.db import migrate as migrate_observability
from claims_onboarding.db import migrate as migrate_claims
from claims_onboarding.demo_story import seed_story
from claims_onboarding.ingestion.crypto import FileKeys, HashKeys
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.ingestion.storage import LocalStore
from claims_onboarding.mapping import service as mapping
from claims_onboarding.mapping.embed import set_embedder
from claims_onboarding.models import ClaimsFile, FileStatus, OutboxEvent, OutboxStatus
from claims_onboarding.notify import events, subscriptions
from claims_onboarding.notify.delivery import Notifier
from claims_onboarding.notify.receiver import create_app
from claims_onboarding.notify.transport import HttpTransport, TransportError
from cryptography.fernet import Fernet
from fastapi import FastAPI
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

LINES: list[str] = []


def say(text: str = "") -> None:
    print(text)  # noqa: T201
    LINES.append(text)


def need(ok: object, what: str) -> None:
    """The drill's own checks: a failed one stops it (a drill that proves nothing is worse)."""
    if not ok:
        raise SystemExit(f"drill failed: {what}")


def found[T](value: T | None, what: str) -> T:
    if value is None:
        raise SystemExit(f"drill failed: {what}")
    return value


def stamp() -> str:
    return datetime.now(UTC).strftime("%H:%M:%S")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Receiver:
    def __init__(self, port: int) -> None:
        self.port = port
        self.app: FastAPI | None = None
        self.server: uvicorn.Server | None = None
        self.thread: threading.Thread | None = None

    def start(self, secret: str) -> FastAPI:
        self.app = self.app or create_app(secret)
        server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port,
                                               log_level="error"))  # fmt: skip
        self.server = server
        self.thread = threading.Thread(target=server.run, daemon=True)
        self.thread.start()
        while not server.started:
            time.sleep(0.05)
        return self.app

    def stop(self) -> None:
        if self.server and self.thread:
            self.server.should_exit = True
            self.thread.join(timeout=10)


def rows(factory: sessionmaker[Session]) -> list[OutboxEvent]:
    with factory() as s:
        return list(s.scalars(select(OutboxEvent).order_by(OutboxEvent.created_at)))


def make_due(factory: sessionmaker[Session]) -> None:
    with factory() as s:
        for r in s.scalars(select(OutboxEvent).where(OutboxEvent.status == OutboxStatus.PENDING)):
            r.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        s.commit()


def show(factory: sessionmaker[Session], title: str) -> None:
    now = datetime.now(UTC)
    say(f"[{stamp()}] {title}")
    for r in rows(factory):
        wait = (
            f", next try in {(r.next_attempt_at - now).total_seconds():.0f}s"
            if r.status == OutboxStatus.PENDING
            else ""
        )
        say(f"    event {str(r.event_id)[:8]}: {r.status:7} attempts={r.attempts} "
            f"last_error={r.last_error}{wait}")  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--write", type=Path, help="also write the transcript to this file")
    args = parser.parse_args(argv)
    migrations = [migrate_auth, migrate_observability, migrate_guardrails, migrate_claims]
    with temporary_database(test_database_admin_url(), migrations, prefix="drill") as url, \
            tempfile.TemporaryDirectory() as tmp:  # fmt: skip
        engine = create_engine(url)
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        keys = FileKeys.from_env({"CLAIMS_FILE_KEYS": Fernet.generate_key().decode()})
        hash_keys = HashKeys.from_env({"CLAIMS_HASH_KEYS": "drill-hash-key-" + "x" * 32})
        ing = Ingestion(store=LocalStore(Path(tmp) / "store"), file_keys=keys, hash_keys=hash_keys)
        say("# Outage and recovery drill")
        say()
        say(
            f"Run {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')} on a local scratch database. "
            "No live service is touched."
        )
        say()
        say("```")
        with request_context(f"drill-{uuid.uuid4()}"), factory() as session:
            tenant = Tenant(id=uuid.uuid4(), slug="demo", name="Demo (synthetic)")
            session.add(tenant)
            session.flush()
            pw = hash_password("drill-pass-" + "x" * 12)
            for name, role in (("demo-admin", Role.ADMIN), ("demo-analyst", Role.ANALYST),
                               ("demo-reviewer", Role.ANALYST)):  # fmt: skip
                session.add(
                    User(
                        id=uuid.uuid4(),
                        tenant_id=tenant.id,
                        username=name,
                        email=f"{name}@example.test",
                        password_hash=pw,
                        role=role,
                    )
                )
            session.flush()
            set_embedder(None)
            seed_story(session, ing)
            session.commit()
            scope = TenantScope(tenant.id)
            admin = found(
                session.scalar(select(User).where(User.username == "demo-admin")),
                "the demo admin exists",
            )
            import os

            os.environ["ALLOWED_SOURCE_HOSTS"] = "127.0.0.1"
            receiver = Receiver(free_port())
            sub, secret = subscriptions.create(
                session, scope, admin, keys, name="ops",
                url=f"http://127.0.0.1:{receiver.port}/hook")  # fmt: skip
            session.commit()
            for _ in range(4):
                events.emit_ping(session, scope, sub)
            session.commit()
            notifier = Notifier(factory, file_keys=keys, transport=HttpTransport(),
                                sleep=lambda _s: None, spawn=lambda fn: None)  # fmt: skip

            say("-- 1. The receiver is DOWN")
            show(factory, "4 events queued (pending, 0 attempts)")
            say(f"[{stamp()}] delivery round 1 -> {notifier.deliver()}")
            show(factory, "after round 1: refused, kept, scheduled for later")
            make_due(factory)
            say(f"[{stamp()}] delivery round 2 (time passes) -> {notifier.deliver()}")
            show(factory, "after round 2: the wait is longer, nothing was lost")
            say()
            say("-- 2. The receiver is back")
            live = receiver.start(secret)
            make_due(factory)
            say(f"[{stamp()}] delivery round 3 -> {notifier.deliver()}")
            show(factory, "after round 3: the outbox drained")
            stats: dict[str, int] = live.state.stats
            say(f"[{stamp()}] receiver counted: {stats}")
            say(f"[{stamp()}] delivery round 4 -> {notifier.deliver()}  (nothing left: no repeats)")
            need(stats["received"] == 4 and stats["duplicates_ignored"] == 0, "no repeats")

            say()
            say("-- 3. An answer is lost: the same event is sent twice, acted on once")
            events.emit_ping(session, scope, sub)
            session.commit()

            class LostAnswer(HttpTransport):
                posts = 0

                def post(self, url: str, body: bytes, headers: dict[str, str], *, guard: bool,
                         proxy: bool) -> int:  # fmt: skip
                    LostAnswer.posts += 1
                    status = super().post(url, body, headers, guard=guard, proxy=proxy)
                    if LostAnswer.posts == 1:
                        raise TransportError("timeout")  # the receiver got it; the 204 was lost
                    return status

            lossy = Notifier(factory, file_keys=keys, transport=LostAnswer(),
                             sleep=lambda _s: None, spawn=lambda fn: None)  # fmt: skip
            say(f"[{stamp()}] delivery -> {lossy.deliver()} after {LostAnswer.posts} posts")
            say(f"[{stamp()}] receiver counted: {stats}  (one recorded, one repeat ignored)")
            need(stats == {"received": 5, "duplicates_ignored": 1}, "one repeat ignored")
            receiver.stop()

            say()
            say("-- 4. The model provider is DOWN (a mapping run)")
            masked = found(
                session.scalar(select(ClaimsFile).where(ClaimsFile.status == FileStatus.MASKED)),
                "a masked file in the story",
            )

            class Down:
                def complete(self, *_a: Any, **_k: Any) -> Any:  # noqa: ANN401
                    raise GatewayError("no provider is available")

            analyst = found(
                session.scalar(select(User).where(User.username == "demo-analyst")),
                "the demo analyst exists",
            )
            set_embedder(_FakeEmbedder())
            run = mapping.run(session, scope, analyst, masked.id, gateway=Down())
            note = run.result["model_call"]
            say(f"[{stamp()}] mapping run config: {run.config}")
            say(f"[{stamp()}] recorded: called={note['called']} reason={note['reason']} "
                f"({note['meaning']})")  # fmt: skip
            say(
                "[screen] No new model call. the model provider could not be reached. Choose the "
                'target by hand on Mapping, or use its "Suggest without a model" button.'
            )
            say(f"[{stamp()}] the suggestions still exist (non-model signals): "
                f"{sum(1 for s in run.result['suggestions'] if s['decision'] == 'suggest')} "
                f"of {len(run.result['suggestions'])} columns")  # fmt: skip
        say("```")
        engine.dispose()
    if args.write:
        args.write.write_text("\n".join(LINES) + "\n", "utf-8")
    return 0


class _FakeEmbedder:
    """A deterministic stand-in so the drill needs no embedding model or network."""

    name = "drill-embedder"
    dim = 384

    def embed(self, texts: Sequence[str], kind: Literal["query", "passage"]) -> list[list[float]]:
        import hashlib
        import math
        import re

        out = []
        for t in texts:
            v = [0.0] * self.dim
            for w in re.findall(r"[a-z0-9]+", t.lower()):
                v[int(hashlib.sha256(w.encode()).hexdigest(), 16) % self.dim] += 1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out


if __name__ == "__main__":
    sys.exit(main())
