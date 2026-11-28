"""Name heuristics ported from the old app (``claims_onboarding/mapping.py`` there).

Unchanged from the original: the abbreviation table, the field words, the word-overlap
score (the distinctive word must match; extra heading words cost 0.05 each), and the
thresholds: **abstain below 0.5**, **ambiguous when two candidates are within 0.15**.
Added: ``paid_date`` (the dictionary's 13th field) and per-column scores for every
target, so the combiner can use them as one signal among three. Headings only, never
values.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

ABSTAIN_BELOW = 0.5
AMBIGUOUS_GAP = 0.15

ABBREVIATIONS = {
    "clm": "claim", "mbr": "member", "mem": "member", "subscriber": "member", "insured": "member",
    "patient": "member", "pt": "member", "prov": "provider", "rendering": "provider",
    "dos": "service date", "svc": "service", "srv": "service", "dx": "diagnosis",
    "diag": "diagnosis",
    "icd": "diagnosis", "cpt": "procedure", "hcpcs": "procedure", "proc": "procedure",
    "pos": "place of service", "chg": "billed", "charge": "billed", "charges": "billed",
    "billed": "billed", "pd": "paid", "amt": "amount", "allwd": "allowed", "allow": "allowed",
    "sts": "status", "stat": "status", "dob": "dob", "birth": "dob", "nbr": "id", "num": "id",
    "no": "id", "number": "id", "ref": "id", "dt": "date",
}  # fmt: skip

FIELD_WORDS = {
    "claim_id": {"claim", "id"}, "member_id": {"member", "id"}, "member_dob": {"member", "dob"},
    "provider_npi": {"provider", "npi"}, "service_date": {"service", "date"},
    "paid_date": {"paid", "date"},
    "diagnosis_code": {"diagnosis", "code"}, "procedure_code": {"procedure", "code"},
    "place_of_service": {"place", "of", "service"}, "billed_amount": {"billed", "amount"},
    "allowed_amount": {"allowed", "amount"}, "paid_amount": {"paid", "amount"},
    "claim_status": {"claim", "status"},
}  # fmt: skip
GENERIC = {"id", "code", "amount", "date", "of"}


def words(heading: str) -> set[str]:
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", heading)
    out: list[str] = []
    for token in re.findall(r"[a-z0-9]+", text.lower()):
        out.extend(ABBREVIATIONS.get(token, token).split())
    return set(out)


def score_heading(field: str, heading: str) -> tuple[float, list[str]] | None:
    """Word-overlap score of a heading for a field, or ``None`` if they don't match."""
    target = FIELD_WORDS.get(field, set(field.split("_")))
    found = words(heading)
    overlap = target & found
    if not overlap:
        return None
    distinctive = target - GENERIC
    if distinctive and not distinctive & found:
        return None
    return len(overlap) / len(target) - 0.05 * len(found - target), sorted(overlap)


def column_scores(heading: str, fields: Sequence[str]) -> dict[str, float]:
    """Every field's score for one heading (fields that don't match are left out), clamped
    to [0, 1]."""
    scores = {}
    for field in fields:
        match = score_heading(field, heading)
        if match is not None:
            scores[field] = max(0.0, min(1.0, match[0]))
    return scores


def reason(heading: str, field: str) -> str:
    match = score_heading(field, heading)
    return "Heading words match: " + ", ".join(match[1]) + "." if match else ""
