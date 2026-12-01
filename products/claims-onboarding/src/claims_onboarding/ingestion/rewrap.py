"""Rotate ``CLAIMS_FILE_KEYS`` (ADR 0027): re-encrypt what the key wraps under the newest key.

Three things are encrypted with the key-encryption key: each file's data key
(``files.wrapped_key``), a webhook subscriber's sealed URL and secret, and a watch folder's
sealed credentials. The raw files and parsed rows are encrypted by the data keys, not by this
key, so they are never rewritten. After ``rewrap`` every value is under the first listed key and
the old keys can be removed from ``CLAIMS_FILE_KEYS``.

Safe to run again (values already under the first key are left alone); ``dry_run`` changes
nothing; if any value can't be read with the listed keys (its key was already removed), nothing
is changed and the error says how many.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ai_platform_auth.audit import audit
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from claims_onboarding.ingestion.crypto import FileKeys, KeyConfigError
from claims_onboarding.models import ClaimsFile, FileSource, WebhookSubscription

# (label, model, the column that holds a value wrapped by the key-encryption key)
WRAPPED: tuple[tuple[str, Any, str], ...] = (
    ("file data keys", ClaimsFile, "wrapped_key"),
    ("webhook subscribers", WebhookSubscription, "credentials_enc"),
    ("watch folders", FileSource, "credentials_enc"),
)


@dataclass
class Count:
    what: str
    total: int = 0
    current: int = 0  # already under the first key
    stale: int = 0  # under an older key: rewrapped (or, in a check, still to do)
    unreadable: int = 0  # no listed key opens it


def scan(session: Session, keys: FileKeys) -> list[Count]:
    """How many wrapped values are under the first key, under an older one, or unreadable."""
    counts = []
    for label, model, column in WRAPPED:
        c = Count(label)
        attr = getattr(model, column)
        for (value,) in session.execute(select(attr).where(attr.is_not(None))):
            c.total += 1
            token = bytes(value)
            if keys.is_current(token):
                c.current += 1
                continue
            try:
                keys.rewrapped(token)
            except KeyConfigError:
                c.unreadable += 1
            else:
                c.stale += 1
        counts.append(c)
    return counts


def rewrap(session: Session, keys: FileKeys, *, dry_run: bool = False) -> list[Count]:
    """Re-encrypt every stale wrapped value under the first key. Returns what was (or would be)
    changed. All or nothing: an unreadable value stops it before anything is written."""
    counts = scan(session, keys)
    unreadable = sum(c.unreadable for c in counts)
    if unreadable:
        raise KeyConfigError(
            f"{unreadable} stored value(s) can't be decrypted with the keys in CLAIMS_FILE_KEYS. "
            "Add the key they were written with back to the list, run rewrap again, and only "
            "then remove it. Nothing was changed."
        )
    if dry_run or not any(c.stale for c in counts):
        return counts
    for _label, model, column in WRAPPED:
        attr = getattr(model, column)
        rows = session.execute(select(model.id, attr).where(attr.is_not(None))).all()
        for row_id, value in rows:
            token = bytes(value)
            if not keys.is_current(token):
                session.execute(
                    update(model).where(model.id == row_id).values({column: keys.rewrapped(token)})
                )
    audit(session, "claims.keys.rewrapped", tenant_id=None, user_id=None,
          details={c.what: c.stale for c in counts})  # fmt: skip
    return counts


def summary(counts: list[Count]) -> str:
    return "; ".join(
        f"{c.what}: {c.total} (under the first key {c.current}, under an older key {c.stale}"
        f"{f', unreadable {c.unreadable}' if c.unreadable else ''})"
        for c in counts
    )
