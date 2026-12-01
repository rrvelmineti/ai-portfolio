"""Envelope encryption for raw files and parsed rows, and keyed hashes for rows.

**Encryption.** Each file gets a fresh random Fernet *data key*. It encrypts the raw file
(stored in object storage) and every parsed row (stored in Postgres as ciphertext). The
data key itself is stored only *wrapped*: encrypted with the key-encryption key from
``CLAIMS_FILE_KEYS``.

**Hashes.** Row hashes (exact-row duplicates, near-duplicate files) are HMAC-SHA256 with
a *per-tenant* key derived from ``CLAIMS_HASH_KEYS``, never a plain SHA-256: claim rows
are low-entropy PHI, and a plain hash could be brute-forced back to the row. The file's
own SHA-256 (exact duplicate detection) stays plain: it covers the whole file.

**Rotation** (both secrets): a comma-separated list; the first key is used for new data,
every key still works for old data. For ``CLAIMS_FILE_KEYS``, the ``rewrap`` command of
``python -m claims_onboarding.ingestion`` re-encrypts every wrapped data key and sealed
credential under the first key, so the old key can then be removed (see the runbook). Hashes
record which hash key made them (a fingerprint), so comparisons use the right one.

A value that isn't a Fernet key but is a secret of 32+ characters is turned into one with
SHA-256 (the original claims app's approach), so hosting-generated secrets work too.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ai_platform_common.config import get_env
from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class KeyConfigError(ValueError):
    """A key secret is missing or unusable (message names the variable, never the value)."""


def _secrets(name: str, environ: Mapping[str, str] | None) -> list[str]:
    raw = get_env(name, environ)
    keys = [k.strip() for k in (raw or "").split(",") if k.strip()]
    if not keys:
        raise KeyConfigError(f"{name} is not set")
    return keys


def _fernet(secret: str, name: str) -> Fernet:
    try:
        return Fernet(secret.encode())
    except (ValueError, TypeError):
        if len(secret) < 32:
            raise KeyConfigError(
                f"{name}: each key must be a Fernet key or a secret of 32+ characters"
            ) from None
        return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


@dataclass(frozen=True)
class FileKeys:
    """The key-encryption keys (``CLAIMS_FILE_KEYS``)."""

    kek: MultiFernet
    primary: Fernet | None = None  # the first listed key: the one that encrypts new data

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> FileKeys:
        keys = [_fernet(s, "CLAIMS_FILE_KEYS") for s in _secrets("CLAIMS_FILE_KEYS", environ)]
        return cls(MultiFernet(keys), primary=keys[0])

    def is_current(self, token: bytes) -> bool:
        """Is this wrapped value already under the first (newest) key?"""
        if self.primary is None:
            return False
        try:
            self.primary.decrypt(token)
        except InvalidToken:
            return False
        return True

    def rewrapped(self, token: bytes) -> bytes:
        """The same secret, encrypted with the first key (any listed key can read ``token``)."""
        try:
            return self.kek.rotate(token)
        except InvalidToken:
            raise KeyConfigError(
                "a stored value can't be decrypted with CLAIMS_FILE_KEYS (was its key removed?)"
            ) from None

    def new_data_key(self) -> tuple[DataKey, bytes]:
        """A fresh data key and its wrapped form (the only form ever stored)."""
        raw = Fernet.generate_key()
        return DataKey(Fernet(raw)), self.kek.encrypt(raw)

    def seal(self, secret: Mapping[str, str]) -> bytes:
        """A small secret document (a watch folder's credentials) encrypted with the first
        key; it is stored only in this form and never returned or logged."""
        return self.kek.encrypt(json.dumps(dict(secret), separators=(",", ":")).encode())

    def unseal(self, token: bytes) -> dict[str, str]:
        try:
            data: dict[str, str] = json.loads(self.kek.decrypt(token))
        except InvalidToken:
            raise KeyConfigError(
                "stored credentials can't be decrypted with CLAIMS_FILE_KEYS (was their key "
                "removed?); enter them again"
            ) from None
        return data

    def unwrap(self, wrapped: bytes) -> DataKey:
        try:
            return DataKey(Fernet(self.kek.decrypt(wrapped)))
        except InvalidToken:
            raise KeyConfigError(
                "this file's data key can't be unwrapped with CLAIMS_FILE_KEYS "
                "(was its key removed?)"
            ) from None


@dataclass(frozen=True)
class DataKey:
    fernet: Fernet

    def encrypt(self, data: bytes) -> bytes:
        return self.fernet.encrypt(data)

    def decrypt(self, token: bytes) -> bytes:
        return self.fernet.decrypt(token)

    def encrypt_row(self, cells: Sequence[str]) -> bytes:
        return self.encrypt(canonical_row(cells))

    def decrypt_row(self, token: bytes) -> list[str]:
        cells: list[str] = json.loads(self.decrypt(token))
        return cells


def canonical_row(cells: Sequence[str]) -> bytes:
    return json.dumps(list(cells), ensure_ascii=False, separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True)
class HashKeys:
    """Per-tenant HMAC keys derived from ``CLAIMS_HASH_KEYS`` (first key = current)."""

    secrets: tuple[bytes, ...]

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> HashKeys:
        values = _secrets("CLAIMS_HASH_KEYS", environ)
        if any(len(v) < 32 for v in values):
            raise KeyConfigError("CLAIMS_HASH_KEYS: each key must be at least 32 characters")
        return cls(tuple(v.encode() for v in values))

    @staticmethod
    def fingerprint(secret: bytes) -> str:
        """Which hash key made a hash (safe to store: an HMAC of a constant)."""
        return hmac.new(secret, b"claims-hash-key-fingerprint", hashlib.sha256).hexdigest()[:16]

    @property
    def current(self) -> RowHasher:
        return self.all()[0]

    def all(self) -> list[RowHasher]:
        return [RowHasher(s, self.fingerprint(s)) for s in self.secrets]


@dataclass(frozen=True)
class RowHasher:
    secret: bytes
    key_id: str

    def tenant_key(self, tenant_id: uuid.UUID) -> bytes:
        return hmac.new(self.secret, b"claims-row-hash:" + tenant_id.bytes, hashlib.sha256).digest()

    def row(self, tenant_id: uuid.UUID, cells: Sequence[str]) -> str:
        return hmac.new(
            self.tenant_key(tenant_id), canonical_row(cells), hashlib.sha256
        ).hexdigest()

    def rows(self, tenant_id: uuid.UUID, row_hashes: Sequence[str]) -> str:
        """One hash for a whole file's rows (in order): near-duplicate detection."""
        joined = "\n".join(row_hashes).encode()
        return hmac.new(self.tenant_key(tenant_id), b"rows:" + joined, hashlib.sha256).hexdigest()
