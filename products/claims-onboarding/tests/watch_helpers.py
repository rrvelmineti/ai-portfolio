"""Shared helpers for the watch-folder tests."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

from claims_onboarding import service, watch
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.models import FileSource
from claims_onboarding.watch import Tuning
from sqlalchemy.orm import Session

from .conftest import Org
from .sftp_fake import FakeSftpServer

# no waiting, no retries: tests set what they need
FAST = Tuning(settle_s=0, timeout_s=5, attempts=1, retry_delay=0, sleep=lambda _s: None)


def csv_bytes(tag: str, rows: int = 5) -> bytes:
    """A small, valid claims-like CSV; a different ``tag`` gives different bytes."""
    lines = ["Claim ID,Member ID,Service Date,Billed Amount"]
    lines += [f"{tag}-{n},M{n:04d},2025-01-{n + 1:02d},{10 + n}.00" for n in range(rows)]
    return ("\n".join(lines) + "\n").encode()


def put(folder: Path, name: str, data: bytes, mtime: int = 1_700_000_000) -> Path:
    path = folder / name
    path.write_bytes(data)
    os.utime(path, (mtime, mtime))
    return path


def make_client(session: Session, org: Org, code: str | None = None) -> uuid.UUID:
    client = service.create_client(
        session, org.scope, org.manager, code=code or f"C{uuid.uuid4().hex[:8]}", name="Watched"
    )
    session.commit()
    return client.id


def make_source(session: Session, org: Org, ing: Ingestion, client_id: uuid.UUID,
                server: FakeSftpServer, **over: object) -> FileSource:  # fmt: skip
    args: dict[str, object] = {
        "kind": "sftp", "name": "drop", "host": "127.0.0.1", "port": server.port,
        "username": server.username, "path": "/inbox", "host_key": server.host_key_line,
        "credentials": {"password": server.password},
    }  # fmt: skip
    args.update(over)
    source = watch.create_source(session, org.scope, org.manager, ing.file_keys, client_id,
                                 **args)  # type: ignore[arg-type]  # fmt: skip
    session.commit()
    return source
