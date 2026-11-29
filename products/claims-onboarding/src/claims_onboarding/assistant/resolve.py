"""Find which of the tenant's own clients a question or a model-supplied name means.

Pure string matching over the caller's tenant (never across tenants), so "no such client" and
"a client in another organisation" look the same: the caller only ever learns about its own.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from claims_onboarding.models import Client

_SYNTHETIC = re.compile(r"\(synthetic\)", re.IGNORECASE)


def norm(text: str) -> str:
    """Lower-case words separated by single spaces, punctuation and '(synthetic)' removed."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", _SYNTHETIC.sub(" ", text.lower())).split())


# First words too generic to identify a client on their own.
_GENERIC = frozenset(
    {
        "health",
        "plan",
        "plans",
        "insurance",
        "mutual",
        "group",
        "partners",
        "company",
        "benefits",
        "care",
        "medical",
        "the",
        "american",
        "national",
    }
)


def keys(client: Client) -> set[str]:
    """The ways someone might refer to a client: its code, its name, its name's first two
    words, or its first word when that word says which client it is."""
    name = norm(client.name)
    words = name.split()
    found = {norm(client.code), name}
    if len(words) >= 2:
        found.add(" ".join(words[:2]))
    if words and len(words[0]) >= 4 and words[0] not in _GENERIC:
        found.add(words[0])
    return {k for k in found if len(k) >= 2}


def _has(haystack: str, needle: str) -> bool:
    return f" {needle} " in f" {haystack} "


@dataclass
class Match:
    client: Client | None = None
    ambiguous: list[Client] | None = None  # several clients fit; the caller asks which


def find(clients: Sequence[Client], text: str) -> Match:
    """The client a question (or a name the model extracted) refers to, if exactly one."""
    haystack = norm(text)
    if not haystack:
        return Match()
    hits = {c.id: (c, max(len(k) for k in keys(c) if _has(haystack, k)))
            for c in clients if any(_has(haystack, k) for k in keys(c))}  # fmt: skip
    if not hits:
        return Match()
    best = max(score for _, score in hits.values())
    top = [c for c, score in hits.values() if score == best]
    if len(top) == 1:
        return Match(client=top[0])
    return Match(ambiguous=sorted(top, key=lambda c: c.code))
