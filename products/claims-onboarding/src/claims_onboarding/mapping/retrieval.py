"""Retrieval: similar dictionary fields and previously approved mappings, per column.

Two kinds of examples (``kind``):

- ``field``: one per dictionary field, embedded as a **passage** from its name,
  description and type. Global (not tenant data).
- ``approved``: a client column an analyst approved (its readable header and sample
  shape -> target, including ``unmapped``), embedded as a **query**, like the column it
  will be compared with (e5's symmetric case). Tenant-scoped.

``MemoryIndex`` serves evaluation and unit tests; the app stores the same vectors in
``claims.mapping_examples`` (pgvector) and searches with the same cosine similarity
(``mapping.store``).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from claims_onboarding.mapping.embed import Embedder
from claims_onboarding.mapping.shape import readable
from claims_onboarding.synthetic.dictionary import Dictionary

TOP_K = 5
UNMAPPED = "unmapped"


@dataclass(frozen=True)
class Example:
    kind: str  # "field" | "approved"
    target: str
    text: str
    vector: tuple[float, ...]


@dataclass(frozen=True)
class Hit:
    kind: str
    target: str
    text: str
    similarity: float


class Index(Protocol):
    def search(self, vector: Sequence[float], kind: str, k: int) -> list[Hit]: ...


def field_text(name: str, description: str, type_: str) -> str:
    return f"{readable(name.replace('_', ' '))}: {description} ({type_})"


def field_examples(dictionary: Dictionary, embedder: Embedder) -> list[Example]:
    texts = [field_text(f.name, f.description, f.type) for f in dictionary.fields]
    vectors = embedder.embed(texts, "passage")
    return [Example("field", f.name, t, tuple(v))
            for f, t, v in zip(dictionary.fields, texts, vectors, strict=True)]  # fmt: skip


def approved_examples(pairs: Sequence[tuple[str, str]], embedder: Embedder) -> list[Example]:
    """``pairs``: (column text from ``shape.column_text``, approved target)."""
    vectors = embedder.embed([t for t, _ in pairs], "query")
    return [Example("approved", target, text, tuple(v))
            for (text, target), v in zip(pairs, vectors, strict=True)]  # fmt: skip


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class MemoryIndex:
    """Examples in a list; exact cosine search."""

    def __init__(self, examples: Sequence[Example] = ()) -> None:
        self.examples = list(examples)
        self._matrix: dict[str, Any] = {}

    def add(self, examples: Sequence[Example]) -> None:
        self.examples.extend(examples)
        self._matrix.clear()

    def search(self, vector: Sequence[float], kind: str, k: int) -> list[Hit]:
        import numpy as np

        if kind not in self._matrix:
            chosen = [e for e in self.examples if e.kind == kind]
            if not chosen:
                self._matrix[kind] = ([], None)
            else:
                m = np.array([e.vector for e in chosen], dtype=float)
                norms = np.linalg.norm(m, axis=1, keepdims=True)
                self._matrix[kind] = (chosen, m / np.where(norms == 0, 1, norms))
        chosen, m = self._matrix[kind]
        if not chosen:
            return []
        q = np.asarray(vector, dtype=float)
        sims = m @ (q / (np.linalg.norm(q) or 1.0))
        order = np.argsort(-sims)[:k]
        return [Hit(chosen[j].kind, chosen[j].target, chosen[j].text, float(sims[j]))
                for j in order]  # fmt: skip


@dataclass(frozen=True)
class ColumnRetrieval:
    """Per target: best similarity to its dictionary field and to approved examples."""

    field_sim: dict[str, float]
    approved_sim: dict[str, float]
    hits: list[Hit]


def retrieve(index: Index, vector: Sequence[float], fields: Sequence[str],
             k: int = TOP_K) -> ColumnRetrieval:  # fmt: skip
    field_hits = index.search(vector, "field", len(fields))
    approved_hits = index.search(vector, "approved", k)
    field_sim = {h.target: h.similarity for h in field_hits}
    approved: dict[str, float] = {}
    for h in approved_hits:
        approved[h.target] = max(approved.get(h.target, 0.0), h.similarity)
    return ColumnRetrieval(field_sim, approved, field_hits[:k] + approved_hits)
