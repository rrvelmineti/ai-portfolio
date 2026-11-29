"""The local demo's watch folder (``scripts/seed_walkthrough.py``; ADR 0016).

Gives client 1 (Northwind Health) an SFTP source that points at the compose ``sftp``
service, with one synthetic file waiting in its folder, so "Poll now" on the Intake screen
has something to pull. Local demo only: the hosted demo has no poller and no SFTP server.

The server's host key is read once, here, over the compose network, and pinned (that is
trust-on-first-use, acceptable for a throwaway container; real sources are pinned by an
admin from a key they got out of band). Everything is synthetic; the password comes from
the environment and is only ever sealed into the source's credentials.
"""

from __future__ import annotations

import base64
import io
import json
import posixpath
from dataclasses import dataclass

import paramiko
from ai_platform_auth import TenantScope
from ai_platform_auth.models import Tenant, User
from sqlalchemy import select
from sqlalchemy.orm import Session

from claims_onboarding import watch
from claims_onboarding.ingestion.netguard import connect_checked
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.models import Client, FileSource
from claims_onboarding.synthetic.dictionary import SYNTHETIC_DIR
from claims_onboarding.synthetic.profiles import CLIENTS
from claims_onboarding.synthetic.seed import DEMO_TENANT

DEMO_CLIENT = 1
SOURCE_NAME = "Claims drop (SFTP)"
FOLDER = "/upload"
TIMEOUT = 15.0
WAITING_MTIME = 1_700_000_000  # long ago: never "still being written"


@dataclass(frozen=True)
class SftpTarget:
    host: str
    port: int
    username: str
    password: str


def _key_line(key: paramiko.PKey) -> str:
    return f"{key.get_name()} {base64.b64encode(key.asbytes()).decode()}"


def _open(target: SftpTarget, pinned: str | None) -> tuple[paramiko.Transport, str]:
    """Connect (through the SSRF guard) and return the transport and the server's key line;
    with ``pinned`` the key must match before the password is sent."""
    transport = paramiko.Transport(connect_checked(target.host, target.port, TIMEOUT))
    try:
        transport.start_client(timeout=TIMEOUT)
        line = _key_line(transport.get_remote_server_key())
        if pinned is not None and line != pinned:
            raise watch.SourceInvalid("the demo SFTP server's host key changed")
    except Exception:
        transport.close()
        raise
    return transport, line


def scan_host_key(target: SftpTarget) -> str:
    transport, line = _open(target, None)
    transport.close()
    return line


def stage_waiting_file(target: SftpTarget, host_key: str, name: str, data: bytes) -> None:
    """Empty the demo folder (earlier pulls included) and put one file in it."""
    transport, _ = _open(target, host_key)
    try:
        transport.auth_password(target.username, target.password)
        sftp = paramiko.SFTPClient.from_transport(transport)
        if sftp is None:  # pragma: no cover - the server refused the subsystem
            raise watch.SourceInvalid("the demo SFTP server has no SFTP subsystem")
        for sub in ("", "processed", "rejected"):
            folder = posixpath.join(FOLDER, sub)
            try:
                entries = sftp.listdir_attr(folder)
            except OSError:
                continue
            for entry in entries:
                if entry.st_mode is not None and not entry.st_mode & 0o040000:
                    sftp.remove(posixpath.join(folder, entry.filename))
        path = posixpath.join(FOLDER, name)
        sftp.putfo(io.BytesIO(data), path)
        sftp.utime(path, (WAITING_MTIME, WAITING_MTIME))
        sftp.close()
    finally:
        transport.close()


def ensure_drop_bucket(endpoint: str, bucket: str, access_key: str, secret_key: str) -> str:
    """Create the demo bucket on the compose S3 service if it isn't there (idempotent). No
    source points at it: it's for trying an S3 watch folder by hand."""
    import boto3
    from botocore.config import Config
    from botocore.exceptions import ClientError

    from claims_onboarding.ingestion.netguard import guarded_network, parse_endpoint
    from claims_onboarding.ingestion.remote import clean_bucket

    parse_endpoint(endpoint)  # the same checks as a real source: an allowed host only
    clean = clean_bucket(bucket)
    with guarded_network():
        s3 = boto3.client("s3", endpoint_url=endpoint, region_name="us-east-1",
                          aws_access_key_id=access_key, aws_secret_access_key=secret_key,
                          config=Config(proxies={}, connect_timeout=TIMEOUT, read_timeout=TIMEOUT,
                                        retries={"max_attempts": 3},
                                        s3={"addressing_style": "path"}))  # fmt: skip
        try:
            s3.head_bucket(Bucket=clean)
            return f"bucket {clean} exists"
        except ClientError:
            s3.create_bucket(Bucket=clean)
    return f"bucket {clean} created"


def seed_watch_folder(session: Session, ing: Ingestion, target: SftpTarget, *,
                      tenant_slug: str = DEMO_TENANT) -> dict[str, str]:  # fmt: skip
    """Create client 1's SFTP source and stage its waiting file (only when the source is
    new, so a re-run never re-offers a file that was already pulled). The caller commits."""
    tenant = session.scalar(select(Tenant).where(Tenant.slug == tenant_slug))
    if tenant is None:
        raise watch.SourceInvalid(f"tenant {tenant_slug!r} not found")
    scope = TenantScope(tenant.id)
    admin = session.scalar(select(User).where(User.tenant_id == tenant.id,
                                              User.username == "demo-admin"))  # fmt: skip
    profile = next(c for c in CLIENTS if c.number == DEMO_CLIENT)
    client = session.scalar(scope.apply(select(Client), Client).where(Client.code == profile.code))
    if admin is None or client is None:
        raise watch.SourceInvalid("run scripts/seed_demo.py (demo users and clients) first")
    existing = session.scalar(scope.apply(select(FileSource), FileSource).where(
        FileSource.client_id == client.id, FileSource.name == SOURCE_NAME))  # fmt: skip
    if existing is not None:
        return {"watch_folder": "already seeded"}
    manifest = json.loads((SYNTHETIC_DIR / "manifest.json").read_text("utf-8"))
    entry = next(e for e in manifest["files"] if e["client"] == DEMO_CLIENT and e["week"] == 1)
    name = entry["path"].rsplit("/", 1)[1]
    host_key = scan_host_key(target)
    watch.create_source(session, scope, admin, ing.file_keys, client.id, kind="sftp",
                        name=SOURCE_NAME, host=target.host, port=target.port,
                        username=target.username, path=FOLDER, host_key=host_key,
                        credentials={"password": target.password})  # fmt: skip
    stage_waiting_file(target, host_key, name, (SYNTHETIC_DIR / entry["path"]).read_bytes())
    return {"watch_folder": f"{client.code}: {name} is waiting on {target.host}"}


__all__ = [
    "SftpTarget",
    "ensure_drop_bucket",
    "scan_host_key",
    "seed_watch_folder",
    "stage_waiting_file",
]
