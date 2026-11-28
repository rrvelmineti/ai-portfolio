"""Format-preserving surrogates, and Safe Harbor dates and ZIP codes that keep their shape.

Why not typed placeholders (``<MEMBER_ID_7>``)? They would hand a mapping model the
answer. A surrogate looks like the original but isn't it:

- **deterministic per file:** derived with HMAC from the tenant's hash key and the file
  id, so the same input gives the same surrogate everywhere in that file (duplicate and
  cross-row rules still work on masked data), and a different file gets different ones;
- **same shape:** same length, letter -> letter (case kept), digit -> digit, every
  separator kept;
- **valid where it matters:** NPIs keep a valid NPI check digit, card numbers a valid
  Luhn digit;
- **never** equal to the original or to any other original value of the file's PII
  columns (``reserve``), never shared by two different originals in a file, and never
  spelling a type name (``NPI``, ``ZIP``, ``PERSON``...), so the masked data
  carries no labels. The type lives only in the privacy report.

Dates keep their shape and only the year: ``03/14/2024`` -> ``##/##/2024``. A date of
birth implying an age of 90 or more becomes ``90+`` (Safe Harbor). ZIP codes keep the
first three digits (``000`` for the restricted three-digit areas): ``12345`` -> ``123##``.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Iterable

from ai_platform_guardrails.pii.masking import RESTRICTED_ZIP3
from ai_platform_guardrails.pii.recognizers import luhn_valid

UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
LOWER = UPPER.lower()
DIGITS = "0123456789"
# words a surrogate must never contain (case-insensitive): no type labels in model input
LABELS = ("person", "member", "claim", "npi", "ssn", "phone", "email", "address", "zip", "dob",
          "date", "name", "card", "identifier", "free", "text", "none", "birth")  # fmt: skip
YEAR = re.compile(r"(?<![0-9])((?:18|19|20)[0-9]{2})(?![0-9])")  # a plausible year only
MAX_ATTEMPTS = 50


def _luhn_digit(payload: str) -> str:
    """The digit that makes ``payload + digit`` pass Luhn."""
    for d in DIGITS:
        if luhn_valid(payload + d):
            return d
    raise AssertionError("unreachable: one Luhn digit always fits")  # pragma: no cover


class Surrogates:
    """One file's surrogate namespace."""

    def __init__(self, key: bytes) -> None:
        self._key = key
        self._by_value: dict[tuple[str, str], str] = {}
        self._taken: dict[str, tuple[str, str]] = {}
        self._reserved: set[str] = set()

    def reserve(self, values: Iterable[str]) -> None:
        """Original values no surrogate may equal (so a surrogate never looks like another
        real member's identifier)."""
        self._reserved.update(values)

    def _stream(self, family: str, value: str, attempt: int, length: int) -> bytes:
        out = b""
        block = 0
        while len(out) < length:
            msg = f"{family}\x00{attempt}\x00{block}\x00{value}".encode()
            out += hmac.new(self._key, msg, hashlib.sha256).digest()
            block += 1
        return out

    def _shape(self, value: str, stream: bytes) -> str:
        chars = []
        for ch, b in zip(value, stream, strict=False):
            if ch.isdigit():
                chars.append(DIGITS[b % 10])
            elif ch.isalpha():
                chars.append((UPPER if ch.isupper() else LOWER)[b % 26])
            else:
                chars.append(ch)
        return "".join(chars)

    def _candidate(self, family: str, value: str, attempt: int) -> str:
        stream = self._stream(family, value, attempt, len(value) + 8)
        digits_only = value.isdigit()
        if family == "npi" and digits_only and len(value) == 10:
            body = value[0] + self._shape(value[1:9], stream[1:])
            return body + _luhn_digit("80840" + body)
        if family == "card" and digits_only and 13 <= len(value) <= 19 and luhn_valid(value):
            body = self._shape(value[:-1], stream)
            return body + _luhn_digit(body)
        return self._shape(value, stream)

    def value(self, family: str, value: str) -> str:
        """The surrogate for ``value`` (``family``: "npi", "card" or "plain")."""
        if not any(ch.isalnum() for ch in value):
            return value  # nothing identifying in punctuation alone
        key = (family, value)
        if key in self._by_value:
            return self._by_value[key]
        for attempt in range(MAX_ATTEMPTS):
            candidate = self._candidate(family, value, attempt)
            lowered = candidate.casefold()
            if (candidate == value or candidate in self._taken or candidate in self._reserved
                    or any(label in lowered for label in LABELS)):  # fmt: skip
                continue
            self._by_value[key] = candidate
            self._taken[candidate] = key
            return candidate
        raise RuntimeError("no surrogate found")  # pragma: no cover - 50 HMAC draws


def year_only(value: str) -> str:
    """Keep the shape and the year: every other digit becomes ``#``. Letters (if any) are
    dropped to ``#`` too, so no month names survive."""
    match = YEAR.search(value)
    if match is None:
        return re.sub(r"[0-9A-Za-z]", "#", value)
    start, end = match.span(1)
    masked = re.sub(r"[0-9A-Za-z]", "#", value[:start]) + value[start:end]
    return masked + re.sub(r"[0-9A-Za-z]", "#", value[end:])


def birth_year_only(value: str, as_of_year: int) -> str:
    match = YEAR.search(value)
    if match is not None and as_of_year - int(match.group(1)) >= 90:
        return "90+"
    return year_only(value)


def zip3(value: str) -> str:
    """First three digits kept (``000`` if restricted); later digits become ``#``."""
    digits = re.sub(r"[^0-9]", "", value)
    if len(digits) < 3:
        return re.sub(r"[0-9]", "#", value)
    prefix = "000" if digits[:3] in RESTRICTED_ZIP3 else digits[:3]
    out, kept = [], 0
    for ch in value:
        if ch.isdigit():
            out.append(prefix[kept] if kept < 3 else "#")
            kept += 1
        else:
            out.append(ch)
    return "".join(out)
