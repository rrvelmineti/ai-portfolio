"""Column classification: header first, then sampled values.

Each column gets a PII ``type``, a ``confidence`` (0-1) and the ``method`` that decided it:

- ``correction``: an analyst's saved correction for this client (confidence 1.0);
- ``header+values``: the header suggests a type and the sampled values agree;
- ``header``: the header decides (identifier columns, or no usable values);
- ``values``: no header hint, but the values are clearly dates, NPIs or free text;
- ``default``: nothing points to PII (``NONE``).

Header hints are checked in order on a normalised header (camelCase split, accents
removed), so ``memberName`` is a person, not a member ID, and ``Claim Sts`` is not a
claim number. Date and NPI hints need the values to agree.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from ai_platform_guardrails.pii.recognizers import npi_valid
from ai_platform_guardrails.pii.records import header_entity

from claims_onboarding.synthetic.rules import DATE_FORMATS, parse_date

# Values replaced whole by a format-preserving surrogate.
SURROGATE_TYPES = frozenset({"PERSON", "MEMBER_ID", "CLAIM_NUMBER", "ADDRESS", "PHONE", "EMAIL",
                             "US_SSN", "NPI", "IDENTIFIER", "CREDIT_CARD"})  # fmt: skip
DATE_TYPES = frozenset({"DATE", "DATE_OF_BIRTH"})
ALL_TYPES = SURROGATE_TYPES | DATE_TYPES | {"ZIP_CODE", "FREE_TEXT", "NONE"}
SAMPLE = 25

HINTS: tuple[tuple[re.Pattern[str], str], ...] = tuple((re.compile(rx), t) for rx, t in (
    (r"\b(name|nm|nombre|surname|first name|last name)\b", "PERSON"),
    (r"\b(dob|birth|birthdate|bdt|nacimiento)\b", "DATE_OF_BIRTH"),
    (r"\b(ssn|social security)\b", "US_SSN"),
    (r"npi|\bnational (provider )?id\b", "NPI"),
    (r"\b(claim|clm|reclamo)\b.*\b(id|nbr|no|num|number|ref|control)\b|\bclmid\b"
     r"|\bnumero reclamo\b", "CLAIM_NUMBER"),
    (r"\b(member|mbr|subscriber|afiliado|enrollee|insured)\b.*"
     r"\b(id|no|num|number|nbr|ref|identification)\b|\bid afiliado\b|\bmbrid\b", "MEMBER_ID"),
    (r"\b(address|addr|street|direccion)\b", "ADDRESS"),
    (r"\b(zip|zipcode|postal|postcode)\b", "ZIP_CODE"),
    (r"\b(phone|tel|telephone|mobile|fax)\b", "PHONE"),
    (r"\b(e ?mail)\b", "EMAIL"),
    (r"\b(group|grp|payer|referral|reference|ref|account|acct|policy)\b", "IDENTIFIER"),
    (r"\b(date|dt|dos|fecha)\b", "DATE"),
))  # fmt: skip
REASONS = {
    "NONE": "not an identifier (codes, amounts, statuses or counts): left as is",
    "FREE_TEXT": "free text: scanned with Presidio, found identifiers replaced",
    "DATE": "a date about the person: reduced to the year, shape kept",
    "DATE_OF_BIRTH": "date of birth: reduced to the year (90+ for ages over 89), shape kept",
    "ZIP_CODE": "ZIP code: first three digits kept (000 for restricted areas)",
}


@dataclass(frozen=True)
class ColumnClass:
    position: int
    header: str
    type: str
    confidence: float
    method: str

    @property
    def masked(self) -> bool:
        return self.type != "NONE"

    def to_json(self) -> dict[str, Any]:
        out = asdict(self)
        out["masked"] = self.masked
        out["reason"] = REASONS.get(self.type, "identifier: replaced by a format-preserving "
                                    "surrogate (same length and character classes)")  # fmt: skip
        return out


def normalise_header(header: str) -> str:
    text = unicodedata.normalize("NFKD", header)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def header_hint(header: str) -> str | None:
    h = normalise_header(header)
    for rx, kind in HINTS:
        if rx.search(h):
            return kind
    core = header_entity(header)  # the platform's own header hints, as a fallback
    return core if core in ALL_TYPES else None


def _shares(values: Sequence[str]) -> dict[str, float]:
    if not values:
        return {"date": 0.0, "npi": 0.0, "free_text": 0.0}
    n = len(values)
    dates = sum(1 for v in values if any(parse_date(v, label) for label in DATE_FORMATS))
    npis = sum(1 for v in values if npi_valid(v))
    ten = sum(1 for v in values if re.fullmatch(r"[0-9]{10}", v))
    free = sum(1 for v in values if len(v) >= 25 and len(v.split()) >= 4)
    return {"date": dates / n, "npi": max(npis, ten) / n, "luhn_npi": npis / n,
            "free_text": free / n}  # fmt: skip


def classify_columns(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    corrections: Mapping[str, str] | None = None,
) -> list[ColumnClass]:
    corrections = corrections or {}
    classes = []
    for i, header in enumerate(headers):
        values = [r[i].strip() for r in rows if r[i].strip()][:SAMPLE]
        if header in corrections:
            classes.append(ColumnClass(i, header, corrections[header], 1.0, "correction"))
            continue
        hint, shares = header_hint(header), _shares(values)
        kind, confidence, method = "NONE", 1.0 - max(shares.values(), default=0.0), "default"
        if hint in DATE_TYPES:
            if not values:
                kind, confidence, method = hint, 0.5, "header"
            elif shares["date"] >= 0.5:
                kind, confidence, method = hint, shares["date"], "header+values"
        elif hint == "NPI":
            agree = shares["npi"]
            method = "header+values" if agree >= 0.5 else "header"
            kind, confidence = hint, max(agree, 0.6)
        elif hint is not None:
            kind, confidence, method = hint, 0.9, "header"
        elif shares["luhn_npi"] >= 0.8:
            kind, confidence, method = "NPI", shares["luhn_npi"], "values"
        elif shares["date"] >= 0.8:
            kind, confidence, method = "DATE", shares["date"], "values"
        elif shares["free_text"] >= 0.5:
            kind, confidence, method = "FREE_TEXT", shares["free_text"], "values"
        classes.append(ColumnClass(i, header, kind, round(confidence, 3), method))
    return classes
