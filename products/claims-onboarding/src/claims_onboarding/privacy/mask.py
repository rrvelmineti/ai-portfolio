"""Mask a parsed table column by column, and build the privacy report.

Column-level first (fast): identifier columns are replaced whole by surrogates, date
columns reduced to the year, ZIP codes to ZIP3. Only ``FREE_TEXT`` columns are scanned
with Presidio (core guardrails ``detect`` with the ``hipaa_safe_harbor`` entities), and
what it finds is replaced the same way: surrogates, year-only dates, ZIP3. ``NONE``
columns stay as they are.
"""

from __future__ import annotations

import hmac
import os
import time
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from claims_onboarding.privacy.classify import SURROGATE_TYPES, ColumnClass
from claims_onboarding.privacy.surrogate import Surrogates, birth_year_only, zip3

FAMILY = {"NPI": "npi", "CREDIT_CARD": "card"}


def surrogate_key(tenant_key: bytes, file_id: uuid.UUID) -> bytes:
    """The per-file surrogate key (from the tenant's HMAC hash key and the file id)."""
    return hmac.new(tenant_key, b"claims-surrogates:" + file_id.bytes, "sha256").digest()


@dataclass
class MaskedTable:
    rows: list[list[str]]
    counts: Counter[str] = field(default_factory=Counter)
    seconds: float = 0.0


def free_text_mode() -> str:
    """``CLAIMS_FREE_TEXT``: ``scan`` (default: Presidio finds identifiers inside the text,
    spaCy ``lg``) or ``mask`` (the light profile, ADR 0008: the whole value is replaced by
    a format-preserving surrogate, default-deny, so claims files never need spaCy)."""
    mode = (os.environ.get("CLAIMS_FREE_TEXT") or "scan").strip().lower()
    if mode not in ("scan", "mask"):
        raise ValueError("CLAIMS_FREE_TEXT must be 'scan' or 'mask'")
    return mode


def _free_text(value: str, surrogates: Surrogates,
               as_of_year: int) -> tuple[str, Counter[str]]:  # fmt: skip
    from ai_platform_guardrails.pii.engine import detect
    from ai_platform_guardrails.pii.masking import get_config

    found = detect(value, get_config(), safe_harbor=True)
    out, pos, counts = [], 0, Counter[str]()
    for d in found:
        span = value[d.start : d.end]
        out.append(value[pos : d.start])
        if d.entity == "DATE_TIME":
            out.append(birth_year_only(span, as_of_year))
        elif d.entity == "ZIP_CODE":
            out.append(zip3(span))
        elif d.entity == "AGE":
            digits = "".join(c for c in span if c.isdigit())[:3]
            out.append("90+" if digits and int(digits) > 89 else span)  # under 90 is allowed
        else:
            out.append(surrogates.value(FAMILY.get(d.entity, "plain"), span))
        counts[d.entity] += 1
        pos = d.end
    out.append(value[pos:])
    return "".join(out), counts


def mask_table(
    rows: Sequence[Sequence[str]],
    classes: Sequence[ColumnClass],
    key: bytes,
    *,
    as_of_year: int,
) -> MaskedTable:
    start = time.perf_counter()
    surrogates = Surrogates(key)
    surrogates.reserve(row[c.position] for row in rows for c in classes if c.masked)
    result = MaskedTable([])
    for row in rows:
        masked = []
        for cls, value in zip(classes, row, strict=True):
            if not value.strip() or cls.type == "NONE":
                masked.append(value)
                continue
            if cls.type in SURROGATE_TYPES:
                masked.append(surrogates.value(FAMILY.get(cls.type, "plain"), value))
            elif cls.type in ("DATE", "DATE_OF_BIRTH"):  # a misread DOB still gets 90+
                masked.append(birth_year_only(value, as_of_year))
            elif cls.type == "ZIP_CODE":
                masked.append(zip3(value))
            elif free_text_mode() == "mask":  # light profile: no scanning, all of it goes
                masked.append(surrogates.value("plain", value))
            else:  # FREE_TEXT, scanned
                text, found = _free_text(value, surrogates, as_of_year)
                masked.append(text)
                result.counts.update({f"FREE_TEXT:{k}": v for k, v in found.items()})
                continue
            result.counts[cls.type] += 1
        result.rows.append(masked)
    result.seconds = time.perf_counter() - start
    return result


def privacy_report(classes: Sequence[ColumnClass], table: MaskedTable, *, rows: int,
                   hash_key_id: str, as_of_year: int) -> dict[str, Any]:  # fmt: skip
    """Values-free: column types and counts only."""
    return {
        "version": 1,
        "rows": rows,
        "masked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "masking_ms": round(table.seconds * 1000, 1),
        "ms_per_1000_rows": round(table.seconds * 1000 * 1000 / max(rows, 1), 1),
        "as_of_year": as_of_year,
        "surrogate_key_id": hash_key_id,
        "columns": [c.to_json() for c in classes],
        "masked_counts": dict(sorted(table.counts.items())),
        "unmasked_columns": [
            {"header": c.header, "reason": c.to_json()["reason"]} for c in classes if not c.masked
        ],  # fmt: skip
    }
