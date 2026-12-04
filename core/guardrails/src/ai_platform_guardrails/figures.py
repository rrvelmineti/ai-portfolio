"""Figure grounding: a number in an answer must come from a tool result (ADR 0036).

A model that does arithmetic or remembers a rate will sometimes be wrong with confidence.
So the answer is checked, figure by figure, against what the tools returned: money
(``$60``, ``$1.2k``, ``60 dollars``), percentages (``2%``), points and miles
(``60,000 points``) and cents (``1.5 cents``). A figure the tools did not return, and the
user did not type in the question, is **unsupported**: the caller blocks the answer. The
caller, not this module, decides what happens next (one repair attempt, then a templated
answer built from the tool results alone).

Tool results are JSON. A number counts when it sits under a key whose name says what it is
(``reward_usd``, ``margin_over_runner_up_usd``, ``rate_pct``, ``earn_points_per_dollar``,
``cents_per_point``) or inside a string written with its unit (``"$600"``, ``"2%"``).
Values compare as numbers, so ``60`` matches ``60.00`` and ``1,200`` matches ``1200``.
Nothing is rounded or derived: the tools return the margins and gains themselves, so the
model never has to subtract.

Plain counts ("three cards", "top 2") are not figures and are never checked.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

Kind = Literal["money", "percent", "points", "cents"]

_NUM = r"(\d[\d,]*(?:\.\d+)?)"
_PATTERNS: tuple[tuple[Kind, re.Pattern[str]], ...] = (
    ("money", re.compile(rf"(?<![\w.])\$\s?{_NUM}\s?([kK])?(?![\w])")),
    ("money", re.compile(rf"(?<![\w.$]){_NUM}\s?()(?:dollars?|USD)\b", re.I)),
    ("money", re.compile(rf"\bUSD\s?{_NUM}()(?![\w])", re.I)),
    ("percent", re.compile(rf"(?<![\w.]){_NUM}\s?()(?:%|percent\b)", re.I)),
    ("points", re.compile(rf"(?<![\w.$]){_NUM}\s?([kK])?\s?(?:points?|pts|miles)\b", re.I)),
    ("cents", re.compile(rf"(?<![\w.$]){_NUM}\s?()(?:cents?\b|¢)", re.I)),
)
_KEY_KINDS: tuple[tuple[str, Kind], ...] = (
    ("usd", "money"), ("pct", "percent"), ("percent", "percent"),
    ("points", "points"), ("miles", "points"), ("cents", "cents"),
)  # fmt: skip


@dataclass(frozen=True)
class Figure:
    """One figure: what it measures and its value, normalised (``60.00`` is ``60``)."""

    kind: Kind
    value: str
    text: str  # as written, for messages

    @property
    def key(self) -> tuple[Kind, str]:
        return (self.kind, self.value)


@dataclass(frozen=True)
class FigureCheck:
    """Result of checking one answer."""

    unsupported: tuple[Figure, ...]
    checked: int

    @property
    def ok(self) -> bool:
        return not self.unsupported


def _normal(digits: str, suffix: str = "") -> str | None:
    try:
        value = Decimal(digits.replace(",", ""))
    except InvalidOperation:  # pragma: no cover - the patterns only match numbers
        return None
    if suffix.lower() == "k":
        value *= 1000
    text = format(abs(value).normalize(), "f")
    return text


def extract_figures(text: str) -> list[Figure]:
    """Every money, percent, points and cents figure in ``text``, in order of appearance."""
    found: list[tuple[int, Figure]] = []
    taken: list[tuple[int, int]] = []
    for kind, pattern in _PATTERNS:
        for m in pattern.finditer(text):
            if any(m.start() < end and start < m.end() for start, end in taken):
                continue  # already read as another kind ("$5 dollars" is one figure)
            value = _normal(m.group(1), m.group(2) or "")
            if value is not None:
                taken.append((m.start(), m.end()))
                found.append((m.start(), Figure(kind, value, m.group(0).strip())))
    return [f for _, f in sorted(found, key=lambda pair: pair[0])]


def _key_kind(key: str) -> Kind | None:
    lowered = key.lower()
    hits = [(lowered.find(token), kind) for token, kind in _KEY_KINDS if token in lowered]
    return min(hits)[1] if hits else None


def figures_in(value: object, key: str = "") -> set[tuple[Kind, str]]:
    """The figures a tool result states (see the module docstring for what counts)."""
    out: set[tuple[Kind, str]] = set()
    if isinstance(value, Mapping):
        for k, v in value.items():
            out |= figures_in(v, str(k))
    elif isinstance(value, list | tuple):
        for v in value:
            out |= figures_in(v, key)
    elif isinstance(value, bool) or value is None:
        pass
    elif isinstance(value, int | float | Decimal):
        kind = _key_kind(key)
        digits = _normal(str(value))
        if kind and digits is not None:
            out.add((kind, digits))
    elif isinstance(value, str):
        out |= {f.key for f in extract_figures(value)}
        kind = _key_kind(key)
        if kind and re.fullmatch(r"\s*-?\$?\d[\d,]*(?:\.\d+)?\s*", value):
            digits = _normal(value.replace("$", "").strip().lstrip("-"))
            if digits is not None:
                out.add((kind, digits))
    return out


def check_figures(answer: str, results: Iterable[object], *, question: str = "") -> FigureCheck:
    """Which figures in ``answer`` neither a tool result nor the user's ``question`` states."""
    allowed: set[tuple[Kind, str]] = {f.key for f in extract_figures(question)}
    for result in results:
        allowed |= figures_in(result)
    figures = extract_figures(answer)
    bad = tuple(f for f in figures if f.key not in allowed)
    return FigureCheck(unsupported=bad, checked=len(figures))
