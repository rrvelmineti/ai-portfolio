"""Watch folders: configuring sources (admin only, audited) and polling them (ADR 0016).

A pulled file goes through exactly the same ``ingest()`` as an upload, as the tenant's
inactive ``system:poller`` user, and records its source (``sftp`` / ``s3``) on the intake and
in the audit log. The ledger (``source_objects``) remembers every remote object by path +
size + modification time or ETag + SHA-256, so nothing is ingested twice, even after a
restart. Credentials are encrypted with ``CLAIMS_FILE_KEYS``; nothing here returns, logs or
audits a credential value, and a stored credential is never sent to a different host than the
one it was entered for.
"""

from __future__ import annotations

import hashlib
import os
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import paramiko
from ai_platform_auth import NotFound, Role, TenantScope, User, audit
from ai_platform_auth.models import Tenant
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from claims_onboarding import service
from claims_onboarding.ingestion.crypto import FileKeys, KeyConfigError
from claims_onboarding.ingestion.netguard import (
    SourceHostRefused,
    check_port,
    clean_host,
    guarded_network,
    parse_endpoint,
    validate_source_host,
)
from claims_onboarding.ingestion.pipeline import Ingestion, ingest
from claims_onboarding.ingestion.remote import (
    CONNECT_FAILED,
    HOST_REFUSED,
    PROCESSED,
    REJECTED,
    Folder,
    RemoteSource,
    S3Credentials,
    S3Source,
    SftpCredentials,
    SftpSource,
    SourceConfig,
    SourceError,
    clean_bucket,
    clean_s3_prefix,
    clean_sftp_path,
    parse_host_key,
)
from claims_onboarding.ingestion.sources import RemoteObject
from claims_onboarding.models import (
    FileSource,
    Intake,
    ObjectOutcome,
    SourceKind,
    SourceObject,
)
from claims_onboarding.synthetic.seed import UNUSABLE_PASSWORD_HASH

POLLER_USERNAME = "system:poller"
CLAIM_MINUTES = 15  # a poll that died leaves its claim; it expires after this long
CREDENTIALS_UNREADABLE = "credentials_unreadable"
INTERNAL_ERROR = "internal_error"

# changing any of these sends stored credentials somewhere new: they must be entered again
_ENDPOINT_FIELDS = {
    "sftp": ("host", "port", "username"),
    "s3": ("endpoint_url", "bucket", "region"),
}
_CREDENTIAL_FIELDS = {
    "sftp": ("password", "private_key", "passphrase"),
    "s3": ("access_key_id", "secret_access_key"),
}


class SourceInvalid(ValueError):  # noqa: N818 - a validation message, safe to show
    """A source setting is wrong. The message never contains a credential value."""


def _audit(session: Session, scope: TenantScope, actor_id: uuid.UUID | None, action: str,
           resource_id: uuid.UUID, **details: Any) -> None:  # noqa: ANN401  # fmt: skip
    audit(session, action, tenant_id=scope.tenant_id, user_id=actor_id,
          resource_type="claims_source", resource_id=str(resource_id),
          details={k: (str(v) if isinstance(v, uuid.UUID) else v) for k, v in details.items()
                   if v is not None})  # fmt: skip


# ---------------------------------------------------------------- configuration


def _text(value: object, what: str, *, maximum: int, required: bool = True) -> str | None:
    text = ("" if value is None else str(value)).strip()
    if not text:
        if required:
            raise SourceInvalid(f"{what} is required")
        return None
    if len(text) > maximum or any(ord(ch) < 32 for ch in text):
        raise SourceInvalid(f"{what} is too long or contains control characters")
    return text


def _normalise(kind: str, v: Mapping[str, Any]) -> dict[str, Any]:
    """The cleaned settings of one source; every check that can run without a connection."""
    try:
        out: dict[str, Any] = {
            "name": _text(v.get("name"), "the name", maximum=100),
            "file_pattern": _text(v.get("file_pattern") or "*", "the file pattern", maximum=200),
            "enabled": bool(v.get("enabled", True)),
        }
        interval = int(v.get("interval_minutes") or 15)
        if not 1 <= interval <= 1440:
            raise SourceInvalid("the interval must be 1 to 1440 minutes")
        out["interval_minutes"] = interval
        if kind == "sftp":
            host = clean_host(str(v.get("host") or ""))
            port = check_port(v.get("port"), 22)
            validate_source_host(host, port, 22)  # SSRF: resolves; refuses non-public addresses
            username = _text(v.get("username"), "the user name", maximum=200)
            out.update(
                host=host, port=port, username=username,
                path=clean_sftp_path(str(v.get("path") or "")),
                host_key=str(parse_host_key(str(v.get("host_key") or ""))),
                bucket=None, endpoint_url=None, region=None,
            )  # fmt: skip
        else:
            endpoint = None
            if v.get("endpoint_url"):
                ep = parse_endpoint(str(v["endpoint_url"]))
                validate_source_host(ep.host, ep.port, 443)
                default = 443 if ep.scheme == "https" else 80
                endpoint = f"{ep.scheme}://{ep.host}" + (
                    f":{ep.port}" if ep.port != default else ""
                )
            region = _text(v.get("region"), "the region", maximum=40, required=False)
            out.update(
                bucket=clean_bucket(str(v.get("bucket") or "")),
                endpoint_url=endpoint, region=region,
                path=clean_s3_prefix(str(v.get("path") or "")),
                host=None, port=None, username=None, host_key=None,
            )  # fmt: skip
    except SourceHostRefused:
        raise
    except SourceInvalid:
        raise
    except (ValueError, TypeError) as exc:
        raise SourceInvalid(str(exc)) from None
    return out


def _seal(kind: str, credentials: Mapping[str, Any], keys: FileKeys) -> bytes:
    """Validate the credential document for ``kind`` and encrypt it. Errors never echo a value."""
    allowed = set(_CREDENTIAL_FIELDS[kind])
    given = {k: str(v) for k, v in credentials.items() if v not in (None, "")}
    if unknown := sorted(set(credentials) - allowed):
        raise SourceInvalid(f"unknown credential field(s): {', '.join(unknown)}")
    if any(len(v) > 16384 for v in given.values()):
        raise SourceInvalid("a credential value is too long")
    if kind == "sftp":
        if ("password" in given) == ("private_key" in given):
            raise SourceInvalid("give either a password or a private key")
        if "passphrase" in given and "private_key" not in given:
            raise SourceInvalid("a passphrase only goes with a private key")
    elif set(given) != {"access_key_id", "secret_access_key"}:
        raise SourceInvalid("give both an access key id and a secret access key")
    return keys.seal(given)


def get_source(session: Session, scope: TenantScope, source_id: uuid.UUID) -> FileSource:
    source = session.scalar(scope.apply(select(FileSource), FileSource).where(
        FileSource.id == source_id))  # fmt: skip
    if source is None:
        raise NotFound("source not found")
    return source


def list_sources(session: Session, scope: TenantScope,
                 client_id: uuid.UUID) -> Sequence[FileSource]:  # fmt: skip
    service.get_client(session, scope, client_id)
    return session.scalars(scope.apply(select(FileSource), FileSource).where(
        FileSource.client_id == client_id).order_by(FileSource.created_at)).all()  # fmt: skip


def create_source(session: Session, scope: TenantScope, actor: User, keys: FileKeys,
                  client_id: uuid.UUID, *, kind: str, credentials: Mapping[str, Any],
                  **settings: Any) -> FileSource:  # noqa: ANN401  # fmt: skip
    """A new source (admin only; the API checks the role). Audited without any secret."""
    if kind not in {k.value for k in SourceKind}:
        raise SourceInvalid("the kind must be 'sftp' or 's3'")
    service.get_client(session, scope, client_id)
    clean = _normalise(kind, settings)
    source = FileSource(id=uuid.uuid4(), tenant_id=scope.tenant_id, client_id=client_id, kind=kind,
                        credentials_enc=_seal(kind, credentials, keys), created_by=actor.id,
                        **clean)  # fmt: skip
    session.add(source)
    session.flush()
    _audit(session, scope, actor.id, "claims.source.created", source.id, client_id=client_id,
           kind=kind, name=clean["name"], host=clean.get("host"), bucket=clean.get("bucket"),
           path=clean["path"], has_credentials=True)  # fmt: skip
    return source


_EDITABLE = ("name", "file_pattern", "interval_minutes", "enabled", "path", "host", "port",
             "username", "host_key", "bucket", "endpoint_url", "region")  # fmt: skip


def update_source(session: Session, scope: TenantScope, actor: User, keys: FileKeys,
                  source_id: uuid.UUID, changes: Mapping[str, Any],
                  credentials: Mapping[str, Any] | None = None) -> FileSource:  # fmt: skip
    """Change a source. ``credentials`` replaces the stored ones; it is *required* when the
    host, port, user, endpoint or bucket changes, so a stored credential can't be redirected
    to a server of someone else's choosing."""
    source = get_source(session, scope, source_id)
    kind = source.kind
    current = {f: getattr(source, f) for f in _EDITABLE}
    unknown = sorted(set(changes) - set(_EDITABLE))
    if unknown:
        raise SourceInvalid(f"can't change: {', '.join(unknown)}")
    clean = _normalise(kind, {**current, **changes})
    changed = sorted(f for f in _EDITABLE if f in changes and clean[f] != current[f])
    if set(changed) & set(_ENDPOINT_FIELDS[kind]) and not credentials:
        raise SourceInvalid("the credentials must be entered again when the host, user, "
                            "endpoint or bucket changes")  # fmt: skip
    for field_name in changed:
        setattr(source, field_name, clean[field_name])
    if credentials:
        source.credentials_enc = _seal(kind, credentials, keys)
    source.updated_at = datetime.now(UTC)
    session.flush()
    if changed or credentials:
        _audit(session, scope, actor.id, "claims.source.updated", source.id, fields=changed,
               credentials_changed=bool(credentials))  # fmt: skip
    return source


def recent_objects(session: Session, scope: TenantScope, source_id: uuid.UUID,
                   limit: int = 50) -> Sequence[SourceObject]:  # fmt: skip
    get_source(session, scope, source_id)
    return session.scalars(scope.apply(select(SourceObject), SourceObject).where(
        SourceObject.source_id == source_id).order_by(SourceObject.seen_at.desc())
        .limit(limit)).all()  # fmt: skip


# ---------------------------------------------------------------- polling


@dataclass
class Tuning:
    """Timings and limits of a poll. ``sleep`` is replaceable so tests need no waiting."""

    settle_s: float = 3.0
    timeout_s: float = 20.0
    attempts: int = 3
    retry_delay: float = 0.5
    max_files: int = 20
    sleep: Callable[[float], Any] = field(default=time.sleep, repr=False)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Tuning:
        env = os.environ if environ is None else environ
        return cls(
            settle_s=float(env.get("CLAIMS_POLL_SETTLE_SECONDS") or cls.settle_s),
            timeout_s=float(env.get("CLAIMS_POLL_TIMEOUT_SECONDS") or cls.timeout_s),
            max_files=int(env.get("CLAIMS_POLL_MAX_FILES") or cls.max_files),
        )


@dataclass
class PollResult:
    source_id: uuid.UUID
    accepted: int = 0
    rejected: int = 0
    duplicates: int = 0  # same bytes as a file this source already pulled
    already_seen: int = 0
    skipped_partial: int = 0  # still being written: tried again next run
    skipped_unsafe: int = 0  # names we won't touch (paths, control characters, hidden)
    tracked_only: int = 0  # taken in, but the file couldn't be moved
    retried_moves: int = 0
    limited: bool = False  # more new files were waiting than the per-run limit
    busy: bool = False  # another poll of this source is running
    error: str | None = None  # a short code, e.g. host_key_mismatch

    def to_json(self) -> dict[str, Any]:
        return {k: (str(v) if isinstance(v, uuid.UUID) else v) for k, v in self.__dict__.items()}


def poller_user(session: Session, tenant_id: uuid.UUID) -> User:
    """The tenant's inactive ``system:poller`` account (the actor of pulled files)."""
    user = session.scalar(select(User).where(User.tenant_id == tenant_id,
                                             User.username == POLLER_USERNAME))  # fmt: skip
    if user is None:
        user = User(id=uuid.uuid4(), tenant_id=tenant_id, username=POLLER_USERNAME,
                    email="system-poller@example.invalid", password_hash=UNUSABLE_PASSWORD_HASH,
                    role=Role.ANALYST, is_active=False)  # fmt: skip
        session.add(user)
        session.flush()
    return user


def _claim(session: Session, scope: TenantScope, source_id: uuid.UUID, now: datetime) -> bool:
    stale = now - timedelta(minutes=CLAIM_MINUTES)
    row = session.execute(
        update(FileSource)
        .where(FileSource.tenant_id == scope.tenant_id, FileSource.id == source_id,
               (FileSource.polling_since.is_(None)) | (FileSource.polling_since < stale))
        .values(polling_since=now).returning(FileSource.id)
    ).first()  # fmt: skip
    session.commit()
    return row is not None


def _release(session: Session, scope: TenantScope, source_id: uuid.UUID, now: datetime,
             error: str | None) -> None:  # fmt: skip
    session.execute(update(FileSource).where(
        FileSource.tenant_id == scope.tenant_id, FileSource.id == source_id
    ).values(polling_since=None, last_polled_at=now, last_error=error))  # fmt: skip
    session.commit()


def _build(source: FileSource, keys: FileKeys, limits: Any, tuning: Tuning,  # noqa: ANN401
           seen: Callable[[RemoteObject], bool]) -> RemoteSource:  # fmt: skip
    cfg = SourceConfig(kind=source.kind, path=source.path, file_pattern=source.file_pattern,
                       host=source.host, port=source.port, username=source.username,
                       host_key=source.host_key, bucket=source.bucket,
                       endpoint_url=source.endpoint_url, region=source.region)  # fmt: skip
    secret = keys.unseal(source.credentials_enc or b"") if source.credentials_enc else {}
    common: dict[str, Any] = {
        "limits": limits, "settle_s": tuning.settle_s, "timeout_s": tuning.timeout_s,
        "attempts": tuning.attempts, "retry_delay": tuning.retry_delay,
        "max_files": tuning.max_files, "sleep": tuning.sleep, "seen": seen,
    }  # fmt: skip
    if source.kind == SourceKind.SFTP:
        return SftpSource(cfg, SftpCredentials(secret.get("password"), secret.get("private_key"),
                                               secret.get("passphrase")), **common)  # fmt: skip
    return S3Source(cfg, S3Credentials(secret.get("access_key_id", ""),
                                       secret.get("secret_access_key", "")), **common)  # fmt: skip


def _row(scope: TenantScope, source_id: uuid.UUID, obj: RemoteObject,
         **fields: object) -> SourceObject:  # fmt: skip
    return SourceObject(id=uuid.uuid4(), tenant_id=scope.tenant_id, source_id=source_id,
                        path=obj.path, size_bytes=obj.size, version=obj.version,
                        **fields)  # fmt: skip


def _find(session: Session, scope: TenantScope, source_id: uuid.UUID,
          obj: RemoteObject) -> SourceObject | None:  # fmt: skip
    return session.scalar(scope.apply(select(SourceObject), SourceObject).where(
        SourceObject.source_id == source_id, SourceObject.path == obj.path,
        SourceObject.size_bytes == obj.size, SourceObject.version == obj.version))  # fmt: skip


def _find_sha(session: Session, scope: TenantScope, source_id: uuid.UUID,
              sha: str) -> SourceObject | None:  # fmt: skip
    return session.scalar(
        scope.apply(select(SourceObject), SourceObject)
        .where(SourceObject.source_id == source_id, SourceObject.sha256 == sha)
        .limit(1)
    )


def reason_text(name: str, reasons: Sequence[str]) -> str:
    """The note left next to a rejected file: what intake said (positions and names only)."""
    lines = [f"Rejected by intake: {name}", ""]
    lines += [f"- {r}" for r in reasons]
    lines += ["", "Send a corrected file; it is checked again as a new file."]
    return "\n".join(lines) + "\n"


def _network_code(exc: BaseException) -> str | None:
    """A short code for a failure of the remote side, or ``None`` for anything else."""
    if isinstance(exc, SourceHostRefused):
        return HOST_REFUSED
    if isinstance(exc, SourceError):
        return exc.code
    if isinstance(exc, OSError | EOFError | paramiko.SSHException | BotoCoreError | ClientError):
        return CONNECT_FAILED
    return None


def poll_source(
    session: Session,
    scope: TenantScope,
    source_id: uuid.UUID,
    ing: Ingestion,
    *,
    trigger: str = "manual",
    triggered_by: User | None = None,
    tuning: Tuning | None = None,
    now: datetime | None = None,
) -> PollResult:
    """Poll one source once. Idempotent (the ledger), safe to run twice at once (a claim on
    the source), and every failure ends in a short ``error`` code, never a stack trace."""
    tuning = tuning or Tuning.from_env()
    now = now or datetime.now(UTC)
    source = get_source(session, scope, source_id)
    client_id = source.client_id
    result = PollResult(source_id)
    if not _claim(session, scope, source_id, now):
        result.busy = True
        return result
    error: str | None = None
    try:
        poller = poller_user(session, scope.tenant_id)
        session.commit()

        def seen(obj: RemoteObject) -> bool:
            row = _find(session, scope, source_id, obj)
            if row is None:
                return False
            result.already_seen += 1
            if row.moved_to is None and row.note is None:  # the move didn't happen last time
                folder: Folder = REJECTED if row.outcome == ObjectOutcome.REJECTED else PROCESSED
                reasons = _intake_reasons(session, scope, row)
                row.moved_to, row.note = src.finish(
                    obj, folder, reason_text(obj.name, reasons) if reasons else None
                )
                result.retried_moves += 1
                session.commit()
            return True

        try:
            src = _build(source, ing.file_keys, ing.limits, tuning, seen)
        except KeyConfigError:
            raise SourceError(
                CREDENTIALS_UNREADABLE, "stored credentials can't be decrypted"
            ) from None
        with guarded_network(), src:
            files = src.fetch()
            while True:
                try:
                    incoming = next(files)
                except StopIteration:
                    break
                _process(session, scope, source_id, client_id, src, incoming, poller, ing, result)
            for obj in src.oversize:
                _reject_oversize(session, scope, source_id, src, obj, ing, result)
        result.skipped_partial, result.skipped_unsafe = src.skipped_partial, src.skipped_unsafe
        result.limited = src.limited
    except BaseException as exc:
        session.rollback()
        code = _network_code(exc)
        if code is None:
            _release(session, scope, source_id, now, INTERNAL_ERROR)
            raise
        error = code
        result.error = code
    _release(session, scope, source_id, now, error)
    counts = {k: v for k, v in result.to_json().items()
              if isinstance(v, int) and not isinstance(v, bool) and v}  # fmt: skip
    _audit(session, scope, triggered_by.id if triggered_by else None,
           "claims.source.poll_failed" if error else "claims.source.polled", source_id,
           trigger=trigger, error=error, **counts)  # fmt: skip
    session.commit()
    return result


def _intake_reasons(session: Session, scope: TenantScope, row: SourceObject) -> list[str]:
    if row.intake_id is None:
        return [row.note] if row.note and row.outcome == ObjectOutcome.REJECTED else []
    intake = session.scalar(scope.apply(select(Intake), Intake).where(Intake.id == row.intake_id))
    return list(intake.reasons) if intake is not None else []


def _process(session: Session, scope: TenantScope, source_id: uuid.UUID, client_id: uuid.UUID,
             src: RemoteSource, incoming: Any, poller: User, ing: Ingestion,  # noqa: ANN401
             result: PollResult) -> None:  # fmt: skip
    """One new file: ledger + intake in one transaction, then move it, then record where."""
    obj = incoming.remote
    sha = hashlib.sha256(incoming.data).hexdigest()
    prior = _find_sha(session, scope, source_id, sha)
    folder: Folder
    reason: str | None = None
    if prior is not None:  # the same bytes under another name or time: never a second intake
        row = _row(scope, source_id, obj, sha256=sha, outcome=ObjectOutcome.DUPLICATE,
                   note=f"same bytes as {prior.path}"[:500])  # fmt: skip
        folder = PROCESSED
        result.duplicates += 1
    else:
        try:
            outcome = ingest(session, scope, poller, client_id,
                             replace(incoming, received_by=poller.id), ing,
                             auto_advance=True)  # fmt: skip
        except (
            OSError,
            BotoCoreError,
            ClientError,
        ) as exc:  # our own raw-file store, not the source
            raise RuntimeError("raw file storage failed") from exc
        accepted = outcome.accepted
        verdict = ObjectOutcome.ACCEPTED if accepted else ObjectOutcome.REJECTED
        row = _row(scope, source_id, obj, sha256=sha, intake_id=outcome.intake.id,
                   outcome=verdict)  # fmt: skip
        folder = PROCESSED if accepted else REJECTED
        if accepted:
            result.accepted += 1
        else:
            reason = reason_text(obj.name, outcome.intake.reasons)
            result.rejected += 1
    session.add(row)
    session.commit()  # the intake and its ledger row stand or fall together
    row.moved_to, row.note = src.finish(obj, folder, reason)
    if row.moved_to is None:
        result.tracked_only += 1
    session.commit()


def _reject_oversize(session: Session, scope: TenantScope, source_id: uuid.UUID, src: RemoteSource,
                     obj: RemoteObject, ing: Ingestion, result: PollResult) -> None:  # fmt: skip
    """Over the size limit: never downloaded, so no intake; ledgered and moved with a reason."""
    limit = ing.limits.max_bytes
    note = f"larger than the {limit} byte limit"
    row = _row(scope, source_id, obj, outcome=ObjectOutcome.REJECTED, note=note)
    session.add(row)
    session.commit()
    moved, why = src.finish(obj, REJECTED, reason_text(obj.name, [note]))
    row.moved_to, row.note = moved, (note if moved else f"{note}; {why}"[:500])
    result.rejected += 1
    if moved is None:
        result.tracked_only += 1
    session.commit()


def poll_due(
    factory: sessionmaker[Session],
    ing: Ingestion,
    *,
    only: uuid.UUID | None = None,
    tuning: Tuning | None = None,
    now: datetime | None = None,
) -> list[PollResult]:
    """Poll every enabled source that is due (or just ``only``), across tenants: what the
    ``poll`` command runs."""
    now = now or datetime.now(UTC)
    with factory() as session:
        rows = session.execute(select(FileSource.tenant_id, FileSource.id,
                                      FileSource.last_polled_at, FileSource.interval_minutes)
                               .where(FileSource.enabled.is_(True))).all()  # fmt: skip

    def is_due(last: datetime | None, minutes: int) -> bool:
        return last is None or now - last >= timedelta(minutes=minutes)

    due = [(t, i) for t, i, last, minutes in rows
           if (i == only if only is not None else is_due(last, minutes))]  # fmt: skip
    results = []
    for tenant_id, source_id in due:
        with factory() as session:
            tenant = session.get(Tenant, tenant_id)
            if tenant is None:  # pragma: no cover - the foreign key makes this impossible
                continue
            results.append(poll_source(session, TenantScope(tenant_id), source_id, ing,
                                       trigger="schedule", tuning=tuning, now=now))  # fmt: skip
    return results
