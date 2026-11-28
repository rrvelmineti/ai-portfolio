"""The *shape* of a column's masked sample values, for retrieval and the model.

Masked values already hide identities (Phase 4); the shape abstracts them further into
character classes, which is what tells a date from an amount from an identifier:

    "2024-##-##" -> "9{4}-#{2}-#{2}"     "1,234.50" -> "9,9{3}.9{2}"     "ZG7525546" -> "A{2}9{7}"
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

MAX_LEN = 40


def value_shape(value: str) -> str:
    """Runs of the same class (``9`` digit, ``A``/``a`` letter, others kept) as ``c{n}``."""
    out: list[str] = []
    prev, run = "", 0
    for ch in value.strip():
        cls = "9" if ch.isdigit() else ("A" if ch.isupper() else "a") if ch.isalpha() else ch
        if cls == prev:
            run += 1
            continue
        if prev:
            out.append(prev if run == 1 else f"{prev}{{{run}}}")
        prev, run = cls, 1
    if prev:
        out.append(prev if run == 1 else f"{prev}{{{run}}}")
    return "".join(out)[:MAX_LEN]


def column_shape(values: Sequence[str]) -> str:
    """The most common shape among the non-blank samples (``"blank"`` if all are blank)."""
    shapes = Counter(value_shape(v) for v in values if v.strip())
    if not shapes:
        return "blank"
    return shapes.most_common(1)[0][0]


def column_text(header: str, values: Sequence[str]) -> str:
    """What gets embedded for a client column: its readable header and its sample shape."""
    return f"{readable(header)} | {column_shape(values)}"


def readable(header: str) -> str:
    """``Clm_Nbr`` -> ``Clm Nbr``; ``dateOfBirth`` -> ``date Of Birth``."""
    import re

    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", header)
    return re.sub(r"[_\-./|]+", " ", spaced).strip()
