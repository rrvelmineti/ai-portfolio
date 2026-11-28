"""The claims rules engine (ported from the old app's ``rules.py``; ADR 0015).

A rule is structured, ``{field, type, params, severity}``, and also has a plain-language
form, the old engine's phrases, both ways:

==================  =================================  ==========================
type                params                             text
==================  =================================  ==========================
required            -                                  required
unique              -                                  unique
number              -                                  number
not_negative        -                                  not negative
date                format: "client" | "YYYY-MM-DD"..  date YYYY-MM-DD
not_future          -                                  not in the future
not_before          field                              not before service_date
not_after           field                              not after paid_date
not_greater_than    field                              not greater than billed_amount
icd10               -                                  ICD-10 format
one_of              values: [...]                      one of paid / denied
length              chars: n | digits: n               exactly 5 characters
between             min, max                           between 0 and 50000
==================  =================================  ==========================

Semantics (the old engine's, kept exactly; the Phase 2 checker is the reference):

- a blank value fails only ``required``; every other rule skips blanks;
- a field's typed value (date or amount) comes from the client's date format and amount
  style; a value that fails its own format is never reported again by ``not_future`` or
  cross-field rules, which run only when every value involved parses;
- ``unique`` reports later repeats (case-insensitive), never the first occurrence;
- ``not_future`` compares with an explicit **as-of date** (the file's received date in
  the app), never the wall clock, so a re-run gives the same result.

Rules run a column at a time on decrypted values, in memory only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from claims_onboarding.synthetic.dictionary import Dictionary

DATE_FORMATS: dict[str, tuple[str, re.Pattern[str]]] = {
    "YYYY-MM-DD": ("%Y-%m-%d", re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")),
    "DD/MM/YYYY": ("%d/%m/%Y", re.compile(r"[0-9]{2}/[0-9]{2}/[0-9]{4}")),
    "MM/DD/YYYY": ("%m/%d/%Y", re.compile(r"[0-9]{2}/[0-9]{2}/[0-9]{4}")),
    "DD-MM-YYYY": ("%d-%m-%Y", re.compile(r"[0-9]{2}-[0-9]{2}-[0-9]{4}")),
    "MM-DD-YYYY": ("%m-%d-%Y", re.compile(r"[0-9]{2}-[0-9]{2}-[0-9]{4}")),
    "YYYY/MM/DD": ("%Y/%m/%d", re.compile(r"[0-9]{4}/[0-9]{2}/[0-9]{2}")),
}
AMOUNT_STYLES = ("plain", "currency")
PLAIN_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)")
CURRENCY_NUMBER = re.compile(r"-?\$?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?")
ICD10 = re.compile(r"[A-TV-Z][0-9][0-9A-Z](?:\.?[0-9A-Z]{1,4})?")
FIELD_NAME = re.compile(r"[a-z][a-z0-9_]{0,99}")
CLIENT_FORMAT = "client"

SINGLE = ("number", "not_negative", "date", "icd10", "one_of", "length", "between")
CROSS = ("not_before", "not_after", "not_greater_than")
TYPES = ("required", "unique", "not_future", *SINGLE, *CROSS)
SEVERITIES = ("blocker", "warning")


class RuleError(ValueError):
    """A rule that can't be parsed or whose parameters are invalid (the builder's 422)."""


@dataclass(frozen=True)
class Rule:
    field: str
    type: str
    params: Mapping[str, Any] = dataclass_field(default_factory=dict)
    severity: str = "blocker"

    def text(self, date_format: str | None = None) -> str:
        """Plain language; ``date_format`` resolves ``date (client format)``."""
        p = self.params
        match self.type:
            case "required" | "unique" | "number":
                return self.type
            case "not_negative":
                return "not negative"
            case "date":
                fmt = p["format"]
                return f"date {date_format or fmt}" if fmt == CLIENT_FORMAT else f"date {fmt}"
            case "not_future":
                return "not in the future"
            case "not_before" | "not_after" | "not_greater_than":
                return f"{self.type.replace('_', ' ')} {p['field']}"
            case "icd10":
                return "ICD-10 format"
            case "one_of":
                return "one of " + " / ".join(p["values"])
            case "length":
                if "digits" in p:
                    return f"exactly {p['digits']} digits"
                return f"exactly {p['chars']} characters"
            case "between":
                return f"between {p['min']} and {p['max']}"
        raise RuleError(f"unknown rule type {self.type!r}")  # pragma: no cover - validated


def parse_text(field_name: str, text: str, severity: str = "blocker") -> Rule:
    """The old engine's phrase -> a structured rule (validated)."""
    t = text.strip()
    simple = {"required": "required", "unique": "unique", "number": "number",
              "not negative": "not_negative", "not in the future": "not_future",
              "ICD-10 format": "icd10"}  # fmt: skip
    if t in simple:
        return validate(Rule(field_name, simple[t], {}, severity))
    if m := re.fullmatch(r"date (\S+)", t):
        fmt = CLIENT_FORMAT if m.group(1) in ("(client", "client") else m.group(1)
        return validate(Rule(field_name, "date", {"format": fmt}, severity))
    if m := re.fullmatch(r"not (before|after|greater than) ([a-z0-9_]+)", t):
        kind = "not_" + m.group(1).replace(" ", "_")
        return validate(Rule(field_name, kind, {"field": m.group(2)}, severity))
    if m := re.fullmatch(r"one of (.+)", t):
        values = [v.strip() for v in m.group(1).split("/") if v.strip()]
        return validate(Rule(field_name, "one_of", {"values": values}, severity))
    if m := re.fullmatch(r"exactly (\d+) (digits?|characters?)", t):
        kind = "digits" if m.group(2).startswith("digit") else "chars"
        return validate(Rule(field_name, "length", {kind: int(m.group(1))}, severity))
    if m := re.fullmatch(r"between (-?[0-9.]+) and (-?[0-9.]+)", t):
        return validate(Rule(field_name, "between", {"min": m.group(1), "max": m.group(2)},
                             severity))  # fmt: skip
    raise RuleError(f"not a rule this engine knows: {text!r}")


def validate(rule: Rule, fields: Sequence[str] | None = None) -> Rule:
    """Check a rule's type and parameters (``fields``: the dictionary's field names)."""
    if not FIELD_NAME.fullmatch(rule.field):
        raise RuleError(f"bad field name {rule.field!r}")
    if fields is not None and rule.field not in fields:
        raise RuleError(f"{rule.field!r} is not a dictionary field")
    if rule.type not in TYPES:
        raise RuleError(f"unknown rule type {rule.type!r}; use one of {list(TYPES)}")
    if rule.severity not in SEVERITIES:
        raise RuleError(f"severity must be one of {list(SEVERITIES)}")
    p = dict(rule.params)
    expected: dict[str, set[str]] = {"date": {"format"}, "one_of": {"values"},
                                     "between": {"min", "max"}}  # fmt: skip
    expected.update(dict.fromkeys(CROSS, {"field"}))
    if rule.type == "length":
        if set(p) not in ({"chars"}, {"digits"}):
            raise RuleError("length needs exactly one of 'chars' or 'digits'")
        n = next(iter(p.values()))
        if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= 1000:
            raise RuleError("length must be a whole number from 1 to 1000")
    elif set(p) != expected.get(rule.type, set()):
        raise RuleError(f"{rule.type} takes parameters {sorted(expected.get(rule.type, set()))}")
    if rule.type == "date" and p["format"] not in (CLIENT_FORMAT, *DATE_FORMATS):
        raise RuleError(f"date format must be 'client' or one of {list(DATE_FORMATS)}")
    if rule.type in CROSS:
        other = p["field"]
        if not isinstance(other, str) or not FIELD_NAME.fullmatch(other) or other == rule.field:
            raise RuleError("compare with another field")
        if fields is not None and other not in fields:
            raise RuleError(f"{other!r} is not a dictionary field")
    if rule.type == "one_of":
        values = p["values"]
        ok = isinstance(values, list) and 1 <= len(values) <= 200
        if not ok or not all(isinstance(v, str) and v.strip() and "/" not in v for v in values):
            raise RuleError("one of needs 1-200 non-empty values without '/'")
    if rule.type == "between":
        try:
            lo, hi = Decimal(str(p["min"])), Decimal(str(p["max"]))
        except InvalidOperation:
            raise RuleError("between needs two numbers") from None
        if lo > hi:
            raise RuleError("between: min is greater than max")
    return rule


# ---------------------------------------------------------------- values


def parse_date(value: str, label: str) -> date | None:
    fmt, pattern = DATE_FORMATS[label]
    if not pattern.fullmatch(value):
        return None
    try:
        return datetime.strptime(value, fmt).date()
    except ValueError:
        return None


def parse_amount(value: str, style: str) -> Decimal | None:
    pattern = CURRENCY_NUMBER if style == "currency" else PLAIN_NUMBER
    if not pattern.fullmatch(value):
        return None
    try:
        return Decimal(value.replace("$", "").replace(",", ""))
    except InvalidOperation:  # pragma: no cover - the patterns only admit valid decimals
        return None


@dataclass(frozen=True)
class Context:
    """Per-client formats and the as-of date for date-relative rules."""

    date_format: str
    amount_style: str
    as_of: date

    def __post_init__(self) -> None:
        if self.date_format not in DATE_FORMATS or self.amount_style not in AMOUNT_STYLES:
            raise RuleError("unknown date format or amount style")


def _single_fails(rule: Rule, value: str, ctx: Context) -> bool:
    p = rule.params
    match rule.type:
        case "number":
            return parse_amount(value, ctx.amount_style) is None
        case "not_negative":
            amount = parse_amount(value, ctx.amount_style)
            return amount is not None and amount < 0
        case "date":
            fmt = ctx.date_format if p["format"] == CLIENT_FORMAT else p["format"]
            return parse_date(value, fmt) is None
        case "icd10":
            return ICD10.fullmatch(value.upper()) is None
        case "one_of":
            return value.casefold() not in {v.strip().casefold() for v in p["values"]}
        case "length":
            if "digits" in p:
                return not (value.isascii() and value.isdigit() and len(value) == int(p["digits"]))
            return len(value) != int(p["chars"])
        case "between":
            amount = parse_amount(value, ctx.amount_style)
            return amount is not None and not (Decimal(str(p["min"])) <= amount
                                               <= Decimal(str(p["max"])))  # fmt: skip
    raise RuleError(f"{rule.type} is not a single-value rule")  # pragma: no cover


@dataclass
class Outcome:
    """One rule on one file: the failing 1-based data rows."""

    rule: Rule
    rows: list[int]
    skipped: str | None = None  # e.g. "field not mapped"


def evaluate(columns: Mapping[str, Sequence[str]], rules: Sequence[Rule], ctx: Context,
             dictionary: Dictionary) -> list[Outcome]:  # fmt: skip
    """Run ``rules`` on ``columns`` (target field -> raw values, one per data row).

    A rule whose field (or compared field) isn't in ``columns`` is skipped; a ``required``
    rule on a missing *required* field fails as one blocker "required field not mapped"
    outcome with no rows (decided by the caller, see ``service``).
    """
    stripped = {f: [v.strip() for v in vs] for f, vs in columns.items()}
    typed: dict[str, list[date | Decimal | None]] = {}
    dates: dict[str, date | None] = {}  # dates repeat a lot: parse each distinct value once

    def as_date(v: str) -> date | None:
        if v not in dates:
            dates[v] = parse_date(v, ctx.date_format)
        return dates[v]

    for f, values in stripped.items():
        kind = dictionary.field(f).type if f in dictionary.names else "string"
        if kind == "date":
            typed[f] = [as_date(v) if v else None for v in values]
        elif kind == "decimal":
            typed[f] = [parse_amount(v, ctx.amount_style) if v else None for v in values]
    out = []
    for rule in rules:
        if rule.field not in stripped:
            out.append(Outcome(rule, [], "field not mapped"))
            continue
        values = stripped[rule.field]
        rows: list[int] = []
        if rule.type == "required":
            rows = [i for i, v in enumerate(values, 1) if not v]
        elif rule.type == "unique":
            seen: set[str] = set()
            for i, v in enumerate(values, 1):
                if not v:
                    continue
                key = v.casefold()
                if key in seen:
                    rows.append(i)
                seen.add(key)
        elif rule.type == "not_future":
            mine = typed.get(rule.field, [])
            rows = [i for i, t in enumerate(mine, 1) if isinstance(t, date) and t > ctx.as_of]
        elif rule.type in CROSS:
            other_name = rule.params["field"]
            if other_name not in typed or rule.field not in typed:
                why = f"{other_name} not mapped" if other_name not in stripped else "not comparable"
                out.append(Outcome(rule, [], why))
                continue
            mine, other = typed[rule.field], typed[other_name]
            for i, (a, b) in enumerate(zip(mine, other, strict=True), 1):
                if a is None or b is None or type(a) is not type(b):
                    continue
                if ((rule.type == "not_before" and a < b)  # type: ignore[operator]
                        or (rule.type == "not_after" and a > b)  # type: ignore[operator]
                        or (rule.type == "not_greater_than" and a > b)):  # type: ignore[operator]  # fmt: skip
                    rows.append(i)
        elif (rule.type == "date" and rule.params["format"] in (CLIENT_FORMAT, ctx.date_format)
              and rule.field in typed):  # fmt: skip
            mine = typed[rule.field]  # already parsed in the client's format
            rows = [i for i, (v, t) in enumerate(zip(values, mine, strict=True), 1)
                    if v and t is None]  # fmt: skip
        else:
            rows = [i for i, v in enumerate(values, 1) if v and _single_fails(rule, v, ctx)]
        out.append(Outcome(rule, rows))
    return out


def builtin_rules(dictionary: Dictionary) -> list[Rule]:
    """The dictionary's rules as structured rules (dates in the client's format)."""
    rules = []
    for spec in dictionary.fields:
        for r in spec.rules:
            text = "date client" if r.text.startswith("date ") else r.text
            rules.append(parse_text(spec.name, text, r.severity))
    return rules


def rule_key(rule: Rule) -> str:
    """A stable key for a rule (the same rule gets the same key across versions)."""
    p = rule.params
    extra = p.get("field") or ("digits" if "digits" in p else "chars" if "chars" in p else "")
    return f"{rule.field}.{rule.type}" + (f".{extra}" if extra else "")
