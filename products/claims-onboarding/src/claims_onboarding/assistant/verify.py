"""Checks on what the model wrote, before anyone sees it (ADR 0019).

1. **Citations.** Every item and summary sentence must cite fact ids that exist in the sheet
   code built. An item that cites nothing, or an id that doesn't exist, is dropped.
2. **Numbers.** Every number in the text (digits, and small number words) must appear in the
   facts it cites, outside any quoted staff-written text (an injected "999 blockers" in a
   sign-off reason can't back a number). A sentence or item with a number the facts don't
   back is dropped.
3. **No links or markup.** Links come only from facts; model text with a URL is dropped.

The checks are deliberately blunt: a good answer passes them, a made-up one doesn't, and
when they remove too much the caller uses the deterministic answer instead.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from claims_onboarding.assistant.facts import Fact, without_quotes
from claims_onboarding.assistant.intents import Item, Narration

_NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
_NUMBER_WORDS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty"
)
_WORDS = {w: str(i) for i, w in enumerate(_NUMBER_WORDS.split())}
_WORD = re.compile(r"\b(" + "|".join(_WORDS) + r")\b", re.IGNORECASE)
_LINK = re.compile(r"https?://|www\.|\]\(|<a\s|<script|`", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def _normal(token: str) -> str:
    try:
        return format(Decimal(token.replace(",", "")).normalize(), "f")
    except InvalidOperation:  # pragma: no cover - the pattern only matches numbers
        return token


def numbers(text: str) -> set[str]:
    """Every number in ``text``, normalised (``1,200`` = ``1200``; ``007`` = ``7``;
    ``three`` = ``3``)."""
    found = {_normal(m) for m in _NUMBER.findall(text)}
    found |= {_WORDS[m.lower()] for m in _WORD.findall(text)}
    return found


@dataclass
class Drop:
    where: str  # "summary" or "item"
    reason: str  # unknown_fact | no_citation | unsupported_number | link | empty
    text: str


@dataclass
class Verified:
    summary: str
    summary_facts: list[str]
    items: list[Item]
    drops: list[Drop] = field(default_factory=list)
    checked: int = 0  # sentences and items looked at (for rates)
    checked_items: int = 0  # ... of which items

    @property
    def empty(self) -> bool:
        return not self.items and not self.summary


def _judge(text: str, cited: Sequence[str], facts: dict[str, Fact]) -> str | None:
    """Why ``text`` can't be shown, or None if it can."""
    if not text.strip():
        return "empty"
    if not cited or any(c not in facts for c in cited):
        return "no_citation" if not cited else "unknown_fact"
    if _LINK.search(text):
        return "link"
    allowed: set[str] = set()
    for c in cited:
        allowed |= numbers(without_quotes(facts[c].text))  # staff free text can't back a number
    if numbers(text) - allowed:
        return "unsupported_number"
    return None


def verify(narration: Narration, facts: Iterable[Fact]) -> Verified:
    """Keep only the parts of ``narration`` that pass every check."""
    by_id = {f.id: f for f in facts}
    out = Verified("", [], [])
    kept: list[str] = []
    for sentence in (s for s in _SENTENCE.split(narration.summary.strip()) if s.strip()):
        out.checked += 1
        why = _judge(sentence, narration.summary_facts, by_id)
        if why is None:
            kept.append(sentence.strip())
        else:
            out.drops.append(Drop("summary", why, sentence))
    out.summary = " ".join(kept)
    out.summary_facts = [c for c in narration.summary_facts if c in by_id] if kept else []
    for item in narration.items:
        out.checked += 1
        out.checked_items += 1
        why = _judge(item.text, item.facts, by_id)
        if why is None:
            out.items.append(Item(text=item.text.strip(), facts=list(dict.fromkeys(item.facts))))
        else:
            out.drops.append(Drop("item", why, item.text))
    return out
