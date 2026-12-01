"""Issue letter template v1: the wording the system proposes (ADR 0017).

A letter is structured: system *facts* (rule, severity, client heading, failed-row count,
up to three example row numbers) and a few *texts* an analyst may edit (the summary, each
"how to fix", the closing). Facts are never edited, and nothing here ever holds a claim
value: a letter names columns and rows, not what is in them. Bumping ``TEMPLATE_VERSION``
changes only new drafts; an approved letter keeps the version it was written with.
"""

from __future__ import annotations

from typing import Any

TEMPLATE_VERSION = "1"
MAX_TEXT = 2000  # characters in any one edited text
MAX_EXAMPLE_ROWS = 3

FIX_BY_TYPE = {
    "required": "Please fill this in for every claim line; blank values can't be accepted.",
    "unique": "Each value may appear only once. Please remove or correct the repeated values.",
    "number": "Please send plain numbers only, without letters or symbols.",
    "not_negative": "Amounts can't be negative. Please correct them or send credits separately.",
    "date": "Please send real dates in the format we agreed with you.",
    "not_future": "Dates can't be in the future. Please check them and send the correct dates.",
    "not_before": "This date can't be earlier than the one it is compared with. Please check both.",
    "not_after": "This date can't be later than the one it is compared with. Please check both.",
    "not_greater_than": "This value can't exceed the one it is compared with. Please check both.",
    "icd10": "Please send valid ICD-10 diagnosis codes.",
    "one_of": "Please use only the allowed values listed in the rule.",
    "length": "Please send values of exactly the length the rule asks for.",
    "between": "Please keep values inside the allowed range.",
}
FIX_NOT_FOUND = (
    "We could not find this field in your file. Please add a column for it, or tell us "
    "which existing column holds it."
)
FIX_DEFAULT = "Please correct the affected rows and send the file again."
CLOSING = (
    "Please correct the items above and send us a new file. If anything is unclear, reply "
    "to this letter and we will help."
)


def fix_for(rule_type: str | None, *, found: bool) -> str:
    if not found:
        return FIX_NOT_FOUND
    return FIX_BY_TYPE.get(rule_type or "", FIX_DEFAULT)


def summary_for(*, source: str, client_code: str, sequence: int, rows: int | None,
                issues: int, blockers: int, reason: str | None) -> str:  # fmt: skip
    """The proposed opening paragraph, in plain English."""
    size = f" ({rows:,} rows)" if rows is not None else ""
    head = f"We reviewed file number {sequence}{size} that you sent for {client_code}."
    if source == "signoff_rejection":
        note = f" Our reviewer's note: {reason.strip()}" if reason else ""
        return (
            f"{head} After our final review it can't go live yet.{note} Please see below "
            "what we found and send us a corrected file."
        )
    return (
        f"{head} We found {issues} kind{'s' if issues != 1 else ''} of problem"
        f"{' that' if issues == 1 else 's that'} must be fixed before it can go live "
        f"({blockers} blocking). Each is listed below with where it is and how to fix it."
    )


_SENTINEL = "\u0001note\u0001"


def summary_note(content: dict[str, Any]) -> str | None:
    """If the summary is exactly the template's wording for this letter's facts, return the
    reviewer's note it carries (``""`` if none); ``None`` if an analyst changed it. The fixed
    wording is validated here once, so it need not be re-scanned for names on every approval
    (a short client code in "...that you sent for C3." reads as a person to a small model)."""
    issues = content["issues"]
    kwargs = {"source": content["source"], "client_code": content["client_code"],
              "sequence": content["file_sequence"], "rows": content["rows"],
              "issues": len(issues),
              "blockers": sum(1 for i in issues if i["severity"] == "blocker")}  # fmt: skip
    summary: str = content["summary"]
    if summary == summary_for(reason=None, **kwargs):
        return ""
    if content["source"] != "signoff_rejection":
        return None
    prefix, _, suffix = summary_for(reason=_SENTINEL, **kwargs).partition(_SENTINEL)
    if (
        summary.startswith(prefix)
        and summary.endswith(suffix)
        and len(summary) >= len(prefix) + len(suffix)
    ):
        return summary[len(prefix) : len(summary) - len(suffix)]
    return None


FIXED_FIXES = frozenset({*FIX_BY_TYPE.values(), FIX_NOT_FOUND, FIX_DEFAULT})


def editable_texts(content: dict[str, Any]) -> list[str]:
    """Every text an analyst can change, for checks (length, PII)."""
    return [content["summary"], content["closing"], *(i["fix"] for i in content["issues"])]
