"""SFTP and S3-compatible watch folders (Phase 3b; ADR 0016).

Both sources implement the ``FileSource`` interface: ``fetch()`` yields an ``IncomingFile``
for every new, finished file, which then goes through exactly the same ``ingest()`` as an
upload. They add what a remote folder needs:

- **We connect out.** There is no server of ours. Every connection goes through
  ``netguard`` (no loopback, private or link-local addresses unless the host is in
  ``ALLOWED_SOURCE_HOSTS``).
- **SFTP host keys are pinned.** The server's key is compared with the pinned one *before*
  any password or key is sent; an unknown or changed key is refused.
- **Only the configured folder is read:** no recursion; directories, symlinks and other
  non-regular entries are ignored; remote names get the same checks as upload names; and
  moves to ``processed/`` and ``rejected/`` are built with ``confined()``, which can't leave
  the source folder, whatever a server calls a file.
- **Files still being written are skipped:** a file is taken only if its size and modification
  time (or ETag) are unchanged across two listings a few seconds apart.
- Connecting and listing retry with backoff; every call has a timeout; a run takes at most
  ``max_files`` new files.
"""

from __future__ import annotations

import base64
import contextlib
import fnmatch
import hmac
import io
import posixpath
import re
import stat
import time
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, Literal

import boto3
import paramiko
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from claims_onboarding.ingestion.netguard import (
    SourceHostRefused,
    check_port,
    connect_checked,
    parse_endpoint,
    resolve_checked,
)
from claims_onboarding.ingestion.safety import Limits, clean_filename
from claims_onboarding.ingestion.sources import IncomingFile, RemoteObject

Folder = Literal["processed", "rejected"]
PROCESSED: Folder = "processed"
REJECTED: Folder = "rejected"
REASON_SUFFIX = ".reason.txt"

# short, fixed codes: stored as ``last_error`` and shown, never a raw exception text
HOST_REFUSED = "host_refused"
HOST_KEY_MISMATCH = "host_key_mismatch"
HOST_KEY_MISSING = "host_key_missing"
AUTH_FAILED = "auth_failed"
CONNECT_FAILED = "connect_failed"
LIST_FAILED = "list_failed"


class SourceError(Exception):
    """A poll couldn't run. ``code`` is short and fixed, safe to store and show."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class UnsafePath(ValueError):  # noqa: N818 - a refusal, not a fault
    """A name or path that would leave the source folder."""


class FileChanged(Exception):  # noqa: N818 - control flow: the file changed while read
    """The file's size changed between the listing and the read: it's still being written."""


# ---------------------------------------------------------------- names and paths


def is_safe_name(name: str) -> bool:
    """A remote file name we'll touch: the upload rules (no path, no control characters, at
    most 255 characters), and not hidden (``.`` first: temporary and partial files)."""
    if name in ("", ".", "..") or name.startswith(".") or len(name) > 255:
        return False
    display, problems = clean_filename(name)
    return not problems and display == name


def _check_part(part: str) -> str:
    if not part or part in (".", "..") or "/" in part or "\\" in part or "\x00" in part:
        raise UnsafePath("a name with a path in it can't be used")
    return part


def confined(base: str, *parts: str) -> str:
    """``base/part/...`` for single-segment ``parts``; it can never leave ``base``."""
    root = posixpath.normpath(base) if base else "."
    for part in parts:
        _check_part(part)
    path = posixpath.normpath(posixpath.join(root, *parts))
    if root == ".":
        inside = not path.startswith(("/", ".."))
    else:
        inside = path == root or path.startswith(root.rstrip("/") + "/")
    if not inside:
        raise UnsafePath("the path leaves the source folder")
    return path


def confined_key(prefix: str, *parts: str) -> str:
    """``prefix + part/...`` for an S3 key: always under ``prefix``."""
    for part in parts:
        _check_part(part)
    key = prefix + "/".join(parts)
    if not key.startswith(prefix):  # pragma: no cover - concatenation can't fail this
        raise UnsafePath("the key leaves the source prefix")
    return key


def _clean_text(value: str, what: str) -> str:
    text = (value or "").strip()
    if len(text) > 500:
        raise ValueError(f"the {what} is longer than 500 characters")
    if any(unicodedata.category(ch) == "Cc" for ch in text):
        raise ValueError(f"the {what} contains control characters")
    return text


def clean_sftp_path(value: str) -> str:
    """The folder on the SFTP server (absolute, or relative to the login directory)."""
    text = _clean_text(value, "folder")
    if not text:
        raise ValueError("the folder is required")
    if ".." in text.replace("\\", "/").split("/") or "\\" in text:
        raise ValueError("the folder must not contain '..' or backslashes")
    return posixpath.normpath(text)


def clean_s3_prefix(value: str) -> str:
    """The key prefix (a "folder") in the bucket: ``""`` or ``name/other/``."""
    text = _clean_text(value, "prefix")
    if text.startswith("/") or "\\" in text:
        raise ValueError("the prefix must not start with '/' or contain backslashes")
    segments = [s for s in text.split("/") if s]
    if any(s in (".", "..") for s in segments) or "//" in text:
        raise ValueError("the prefix must not contain '.', '..' or empty segments")
    return "/".join(segments) + "/" if segments else ""


_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")


def clean_bucket(value: str) -> str:
    text = (value or "").strip()
    if not _BUCKET.match(text) or ".." in text:
        raise ValueError("not a valid bucket name (3-63 lowercase letters, digits, - and .)")
    return text


def matches(name: str, pattern: str) -> bool:
    """``pattern``: one or more shell patterns separated by commas, e.g. ``*.csv,*.txt``."""
    patterns = [p.strip().lower() for p in pattern.split(",") if p.strip()] or ["*"]
    return any(fnmatch.fnmatchcase(name.lower(), p) for p in patterns)


def free_name(name: str, version: str, taken: Callable[[str], bool]) -> str:
    """``name``, or ``stem-<version>.ext`` if ``name`` is already in the target folder."""
    if not taken(name):
        return name
    stem, dot, ext = name.rpartition(".")
    token = re.sub(r"[^A-Za-z0-9]", "", version)[:40] or "x"
    candidate = f"{stem}-{token}.{ext}" if dot else f"{name}-{token}"
    return candidate if is_safe_name(candidate) else f"moved-{token}"


# ---------------------------------------------------------------- host keys

_KEY_TYPES = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384",
              "ecdsa-sha2-nistp521", "ssh-rsa")  # fmt: skip


@dataclass(frozen=True)
class PinnedKey:
    type: str
    b64: str

    def __str__(self) -> str:
        return f"{self.type} {self.b64}"

    @property
    def algorithms(self) -> list[str]:
        return (
            ["rsa-sha2-512", "rsa-sha2-256", "ssh-rsa"] if self.type == "ssh-rsa" else [self.type]
        )


def parse_host_key(line: str) -> PinnedKey:
    """``ssh-ed25519 AAAA... [comment]`` (what ``ssh-keyscan`` prints), validated."""
    parts = (line or "").split()
    if len(parts) < 2 or parts[0] not in _KEY_TYPES:
        raise ValueError(
            f"the host key must look like '<type> <base64>' (types: {', '.join(_KEY_TYPES)})"
        )
    try:
        blob = base64.b64decode(parts[1], validate=True)
        size = int.from_bytes(blob[:4], "big")
        embedded = blob[4 : 4 + size].decode("ascii")
    except (ValueError, UnicodeDecodeError):
        raise ValueError("the host key isn't valid base64") from None
    if embedded != parts[0]:
        raise ValueError("the host key's type doesn't match its data")
    return PinnedKey(parts[0], parts[1])


# ---------------------------------------------------------------- configuration


@dataclass(frozen=True)
class SourceConfig:
    """What a connection needs, detached from the database row."""

    kind: str
    path: str  # SFTP folder or S3 prefix (already cleaned)
    file_pattern: str = "*"
    host: str | None = None
    port: int | None = None
    username: str | None = None
    host_key: str | None = None
    bucket: str | None = None
    endpoint_url: str | None = None
    region: str | None = None


@dataclass(frozen=True)
class SftpCredentials:
    password: str | None = field(default=None, repr=False)
    private_key: str | None = field(default=None, repr=False)
    passphrase: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class S3Credentials:
    access_key_id: str = field(repr=False)
    secret_access_key: str = field(repr=False)


# ---------------------------------------------------------------- retries


def _retry[T](fn: Callable[[], T], *, attempts: int, delay: float, sleep: Callable[[float], Any],
              retriable: tuple[type[BaseException], ...]) -> T:  # fmt: skip
    """Run ``fn``; on a transient error wait ``delay * 2**n`` and try again. ``SourceError``
    and ``SourceHostRefused`` (a refusal, not a glitch) are never retried."""
    for attempt in range(attempts):
        try:
            return fn()
        except (SourceError, SourceHostRefused, UnsafePath):
            raise
        except retriable:
            if attempt == attempts - 1:
                raise
            sleep(delay * 2**attempt)
    raise AssertionError("unreachable")  # pragma: no cover


@dataclass(frozen=True)
class RawEntry:
    name: str
    size: int
    version: str


class RemoteSource:
    """Shared behaviour of the SFTP and S3 sources (see the module docstring). Use it as a
    context manager: ``with source: for incoming in source.fetch(): ...``."""

    name = "remote"
    kind = "remote"
    transient: tuple[type[BaseException], ...] = (OSError, EOFError)
    move_errors: tuple[type[BaseException], ...] = (OSError, UnsafePath)

    def __init__(
        self,
        cfg: SourceConfig,
        *,
        limits: Limits | None = None,
        settle_s: float = 3.0,
        timeout_s: float = 20.0,
        attempts: int = 3,
        retry_delay: float = 0.5,
        max_files: int = 20,
        sleep: Callable[[float], Any] = time.sleep,
        seen: Callable[[RemoteObject], bool] | None = None,
    ) -> None:
        self.cfg = cfg
        self.limits = limits or Limits()
        self.settle_s, self.timeout_s = settle_s, timeout_s
        self.attempts, self.retry_delay, self.max_files = attempts, retry_delay, max_files
        self.sleep = sleep
        self.seen = seen
        self.skipped_partial = 0
        self.skipped_unsafe = 0
        self.oversize: list[RemoteObject] = []  # new files over the size limit (not read)
        self.limited = False  # more new files were waiting than ``max_files``

    # -- to implement
    def _open(self) -> None:
        raise NotImplementedError

    def _close(self) -> None:
        raise NotImplementedError

    def _list(self) -> list[RawEntry]:
        """Regular files directly inside the configured folder/prefix. Nothing else."""
        raise NotImplementedError

    def _read(self, obj: RemoteObject, cap: int) -> bytes:
        raise NotImplementedError

    def _move(self, obj: RemoteObject, folder: Folder, reason: str | None) -> str:
        raise NotImplementedError

    def _path_of(self, name: str) -> str:
        raise NotImplementedError

    # -- shared
    def __enter__(self) -> RemoteSource:
        _retry(self._open, attempts=self.attempts, delay=self.retry_delay, sleep=self.sleep,
               retriable=self.transient)  # fmt: skip
        return self

    def __exit__(self, *_exc: object) -> None:
        self._close()

    def _listing(self) -> dict[str, RemoteObject]:
        raw = _retry(self._list, attempts=self.attempts, delay=self.retry_delay,
                     sleep=self.sleep, retriable=self.transient)  # fmt: skip
        out: dict[str, RemoteObject] = {}
        unsafe = 0
        for entry in raw:
            if not is_safe_name(entry.name):
                unsafe += 1
                continue
            if not matches(entry.name, self.cfg.file_pattern):
                continue
            out[entry.name] = RemoteObject(entry.name, entry.size, entry.version,
                                           self._path_of(entry.name))  # fmt: skip
        self.skipped_unsafe = unsafe
        return out

    def candidates(self) -> list[RemoteObject]:
        """Finished files: unchanged (size and version) across two listings
        ``settle_s`` apart. Files that changed or vanished are skipped until the next run."""
        first = self._listing()
        self.sleep(self.settle_s)
        second = self._listing()
        stable: list[RemoteObject] = []
        self.skipped_partial = 0
        for name, obj in first.items():
            again = second.get(name)
            if again is not None and (again.size, again.version) == (obj.size, obj.version):
                stable.append(obj)
            else:
                self.skipped_partial += 1
        self.skipped_partial += sum(1 for name in second if name not in first)
        return sorted(stable, key=lambda o: (o.version, o.name))

    def read(self, obj: RemoteObject) -> bytes | None:
        """The file's bytes, or ``None`` if it's over the size limit (nothing is downloaded).
        Raises ``FileChanged`` if it isn't the size it was listed at."""
        cap = self.limits.max_bytes
        if obj.size > cap:
            return None
        data = self._read(obj, cap)
        if len(data) != obj.size:
            raise FileChanged(obj.name)
        return data

    def finish(self, obj: RemoteObject, folder: Folder, reason: str | None
               ) -> tuple[str | None, str | None]:  # fmt: skip
        """Move the file to ``processed/`` or ``rejected/`` (with a ``.reason.txt`` for a
        rejection). Returns ``(where, None)``, or ``(None, note)`` if moving isn't allowed:
        the file is then just tracked."""
        try:
            return self._move(obj, folder, reason), None
        except self.move_errors as exc:
            return None, f"tracked only: couldn't move the file ({type(exc).__name__})"

    def fetch(self) -> Iterator[IncomingFile]:
        """``FileSource.fetch``: the new, finished files (at most ``max_files``), as
        ``IncomingFile``. The source must be open. Files over the size limit are collected
        in ``oversize`` instead (they're never downloaded)."""
        new = [o for o in self.candidates() if not (self.seen is not None and self.seen(o))]
        self.limited = len(new) > self.max_files
        for obj in new[: self.max_files]:
            try:
                data = self.read(obj)
            except FileChanged:
                self.skipped_partial += 1
                continue
            if data is None:
                self.oversize.append(obj)
                continue
            yield IncomingFile(obj.name, data, self.kind, None, obj)


# ---------------------------------------------------------------- SFTP


def _load_private_key(pem: str, passphrase: str | None) -> paramiko.PKey:
    for cls in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
        try:
            return cls.from_private_key(io.StringIO(pem), password=passphrase)
        except (paramiko.SSHException, ValueError):
            continue
    raise SourceError(AUTH_FAILED, "the private key couldn't be read")


class SftpSource(RemoteSource):
    """Poll a folder on an SFTP server we connect out to (``name`` and ``kind``: ``sftp``)."""

    name = kind = "sftp"
    transient = (OSError, EOFError, paramiko.SSHException)
    move_errors = (OSError, UnsafePath, paramiko.SSHException)

    def __init__(self, cfg: SourceConfig, creds: SftpCredentials, **kwargs: Any) -> None:  # noqa: ANN401
        super().__init__(cfg, **kwargs)
        self._creds = creds
        self._transport: paramiko.Transport | None = None
        self._sftp: paramiko.SFTPClient | None = None
        self.base = cfg.path

    @property
    def _client(self) -> paramiko.SFTPClient:
        if self._sftp is None:
            raise RuntimeError("the source isn't open")
        return self._sftp

    def _path_of(self, name: str) -> str:
        return confined(self.base, name)

    def _open(self) -> None:
        cfg = self.cfg
        try:
            pinned = parse_host_key(cfg.host_key or "")
        except ValueError:
            raise SourceError(
                HOST_KEY_MISSING, "this source has no valid pinned host key"
            ) from None
        if not cfg.host or not cfg.username:
            raise SourceError(CONNECT_FAILED, "the source has no host or user name")
        port = check_port(cfg.port, 22)
        sock = connect_checked(cfg.host, port, self.timeout_s)  # SourceHostRefused if not allowed
        transport = paramiko.Transport(sock)
        transport.banner_timeout = self.timeout_s
        transport.auth_timeout = self.timeout_s
        try:
            transport.get_security_options().key_types = pinned.algorithms
            try:
                transport.start_client(timeout=self.timeout_s)
            except paramiko.SSHException as exc:
                raise ConnectionError("the SSH handshake failed") from exc  # transient: retried
            server_key = transport.get_remote_server_key()
            same = hmac.compare_digest(
                f"{server_key.get_name()} {base64.b64encode(server_key.asbytes()).decode()}",
                str(pinned),
            )
            if not same:  # before any password or key is sent
                raise SourceError(HOST_KEY_MISMATCH, "the server's host key isn't the pinned one")
            creds = self._creds
            try:
                if creds.private_key:
                    key = _load_private_key(creds.private_key, creds.passphrase)
                    transport.auth_publickey(cfg.username, key)
                elif creds.password is not None:
                    transport.auth_password(cfg.username, creds.password)
                else:
                    raise SourceError(AUTH_FAILED, "no credentials are stored for this source")
            except paramiko.AuthenticationException:
                raise SourceError(AUTH_FAILED, "the server refused the credentials") from None
            sftp = paramiko.SFTPClient.from_transport(transport)
            if sftp is None:
                raise SourceError(CONNECT_FAILED, "the server has no SFTP service")
            sftp.get_channel().settimeout(self.timeout_s)  # type: ignore[union-attr]
        except BaseException:
            transport.close()
            raise
        self._transport, self._sftp = transport, sftp

    def _close(self) -> None:
        for closer in (self._sftp, self._transport):
            try:
                if closer is not None:
                    closer.close()
            except Exception:  # noqa: BLE001, S110 - closing is best effort
                pass
        self._sftp = self._transport = None

    def _list(self) -> list[RawEntry]:
        try:
            attrs = self._client.listdir_attr(self.base)
        except (OSError, paramiko.SSHException) as exc:
            if isinstance(exc, FileNotFoundError | PermissionError):
                raise SourceError(LIST_FAILED, "the folder can't be listed") from None
            raise
        # regular files only: a symlink (``S_ISLNK``), directory or device is ignored
        return [
            RawEntry(a.filename, int(a.st_size or 0), str(int(a.st_mtime or 0)))
            for a in attrs
            if a.st_mode is not None and stat.S_ISREG(a.st_mode)
        ]

    def _read(self, obj: RemoteObject, cap: int) -> bytes:
        with self._client.open(obj.path, "rb") as handle:
            return handle.read(cap + 1)

    def _exists(self, path: str) -> bool:
        try:
            self._client.stat(path)
        except FileNotFoundError:
            return False
        return True

    def _move(self, obj: RemoteObject, folder: Folder, reason: str | None) -> str:
        sftp = self._client
        target_dir = confined(self.base, folder)
        if not self._exists(target_dir):
            sftp.mkdir(target_dir)
        name = free_name(obj.name, obj.version, lambda n: self._exists(confined(target_dir, n)))
        dest = confined(target_dir, name)
        try:
            sftp.posix_rename(obj.path, dest)
        except OSError:
            sftp.rename(obj.path, dest)
        if reason:
            try:
                with sftp.open(confined(target_dir, name + REASON_SUFFIX), "wb") as handle:
                    handle.write(reason.encode("utf-8"))
            except (OSError, paramiko.SSHException):  # the file moved; the note is a courtesy
                pass
        return dest


# ---------------------------------------------------------------- S3


class S3Source(RemoteSource):
    """Poll a prefix of a bucket on any S3-compatible store (``name`` and ``kind``: ``s3``).
    Run inside ``netguard.guarded_network()``, which checks every name boto3 resolves."""

    name = kind = "s3"
    transient = (OSError, EOFError, BotoCoreError)
    move_errors = (OSError, UnsafePath, ClientError, BotoCoreError)

    def __init__(self, cfg: SourceConfig, creds: S3Credentials, **kwargs: Any) -> None:  # noqa: ANN401
        super().__init__(cfg, **kwargs)
        self._creds = creds
        self._s3: Any = None
        self.prefix = cfg.path
        self.bucket = cfg.bucket or ""

    def _path_of(self, name: str) -> str:
        return confined_key(self.prefix, name)

    def _open(self) -> None:
        cfg = self.cfg
        if not self.bucket:
            raise SourceError(CONNECT_FAILED, "the source has no bucket")
        if cfg.endpoint_url:
            endpoint = parse_endpoint(cfg.endpoint_url)
            resolve_checked(endpoint.host, endpoint.port)  # refuse before anything connects
        self._s3 = boto3.client(
            "s3",
            endpoint_url=cfg.endpoint_url or None,
            region_name=cfg.region or "us-east-1",
            aws_access_key_id=self._creds.access_key_id,
            aws_secret_access_key=self._creds.secret_access_key,
            config=Config(
                connect_timeout=self.timeout_s,
                read_timeout=self.timeout_s,
                retries={"max_attempts": 1},
                # no HTTP(S)_PROXY from the environment: a proxy would do the DNS lookup
                # itself, and the address check in netguard would never see the target
                proxies={},
                signature_version="s3v4",
                s3={"addressing_style": "path"},
            ),
        )

    def _close(self) -> None:
        if self._s3 is not None:
            self._s3.close()
        self._s3 = None

    def _list(self) -> list[RawEntry]:
        out: list[RawEntry] = []
        try:
            pages = self._s3.get_paginator("list_objects_v2").paginate(
                Bucket=self.bucket, Prefix=self.prefix, Delimiter="/",
                PaginationConfig={"MaxItems": 1000},
            )  # fmt: skip
            for page in pages:
                for item in page.get("Contents", []):
                    rest = item["Key"][len(self.prefix) :]
                    # a marker for the folder itself, or anything nested: not a file here
                    if rest and "/" not in rest:
                        out.append(RawEntry(rest, int(item["Size"]), str(item["ETag"]).strip('"')))
        except ClientError as exc:
            raise SourceError(LIST_FAILED, "the bucket or prefix can't be listed") from exc
        return out

    def _read(self, obj: RemoteObject, cap: int) -> bytes:
        body = self._s3.get_object(Bucket=self.bucket, Key=obj.path)["Body"]
        try:
            data: bytes = body.read(cap + 1)
        finally:
            body.close()
        return data

    def _exists(self, key: str) -> bool:
        try:
            self._s3.head_object(Bucket=self.bucket, Key=key)
        except ClientError:
            return False
        return True

    def _move(self, obj: RemoteObject, folder: Folder, reason: str | None) -> str:
        name = free_name(obj.name, obj.version,
                         lambda n: self._exists(confined_key(self.prefix, folder, n)))  # fmt: skip
        dest = confined_key(self.prefix, folder, name)
        self._s3.copy_object(Bucket=self.bucket, Key=dest,
                             CopySource={"Bucket": self.bucket, "Key": obj.path})  # fmt: skip
        if reason:  # the copy is made; the note is a courtesy
            with contextlib.suppress(ClientError, BotoCoreError):
                self._s3.put_object(
                    Bucket=self.bucket, Key=dest + REASON_SUFFIX,
                    Body=reason.encode("utf-8"), ContentType="text/plain",
                )  # fmt: skip
        self._s3.delete_object(Bucket=self.bucket, Key=obj.path)
        return dest
