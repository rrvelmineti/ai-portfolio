"""HMAC signatures for outbound webhooks.

``X-Claims-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">``. A
receiver recomputes it with the shared secret, compares in constant time, and rejects a
timestamp more than five minutes off (replay window).
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time

HEADER = "X-Claims-Signature"
TOLERANCE_SECONDS = 300
_FORMAT = re.compile(r"^t=(\d{1,12}),v1=([0-9a-f]{64})$")


def new_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(32)


def _mac(secret: str, timestamp: int, body: bytes) -> str:
    return hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


def sign(secret: str, body: bytes, *, timestamp: int | None = None) -> str:
    t = int(time.time()) if timestamp is None else timestamp
    return f"t={t},v1={_mac(secret, t, body)}"


def verify(secret: str, header: str | None, body: bytes, *, now: float | None = None,
           tolerance: int = TOLERANCE_SECONDS) -> bool:  # fmt: skip
    """True only for a well-formed header, made with ``secret`` over exactly ``body``, within
    ``tolerance`` seconds of ``now``. Never raises on bad input."""
    match = _FORMAT.fullmatch(header or "")
    if match is None:
        return False
    timestamp = int(match.group(1))
    current = time.time() if now is None else now
    expected = _mac(secret, timestamp, body)
    ok = hmac.compare_digest(expected, match.group(2))  # constant time
    return ok and abs(current - timestamp) <= tolerance
