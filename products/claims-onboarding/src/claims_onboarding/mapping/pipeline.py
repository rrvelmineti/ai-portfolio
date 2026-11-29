"""The mapping pipeline for one file: heuristics, retrieval and the model, combined.

Pure apart from its inputs: the model context (headers plus masked samples, from
``privacy.service.build_model_context``), the dictionary, an example index and an
embedder. ``mapping.service`` wires it to the database; ``mapping.evaluate`` to the
synthetic files.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from ai_platform_gateway.errors import GatewayError

from claims_onboarding.mapping import heuristics
from claims_onboarding.mapping import llm as llm_module
from claims_onboarding.mapping.combine import (
    ColumnSignals,
    Suggestion,
    assign,
    config_name,
    weights_for,
)
from claims_onboarding.mapping.embed import Embedder
from claims_onboarding.mapping.llm import LlmResult, Vote
from claims_onboarding.mapping.retrieval import ColumnRetrieval, Index, retrieve
from claims_onboarding.mapping.shape import column_text
from claims_onboarding.synthetic.dictionary import Dictionary

ALL_SIGNALS = ("heuristics", "retrieval", "llm")


@dataclass
class PipelineResult:
    config: str
    suggestions: list[Suggestion]
    llm: LlmResult | None = None
    timings_ms: dict[str, float] = field(default_factory=dict)
    column_texts: list[str] = field(default_factory=list)  # for approved examples later

    def to_json(self) -> dict[str, Any]:
        return {
            "config": self.config,
            "suggestions": [s.to_json() for s in self.suggestions],
            "llm": self.llm.to_json() if self.llm else None,
            "timings_ms": self.timings_ms,
        }


@dataclass
class Collected:
    """Every signal for one file, before combining (evaluation fits weights on these)."""

    headers: list[str]
    targets: list[str]
    signals: list[ColumnSignals]
    active: list[str]
    withheld: list[int]
    llm: LlmResult | None
    texts: list[str]
    timings_ms: dict[str, float]
    retrieval_error: str | None = None


def collect(
    context: dict[str, Any],
    dictionary: Dictionary,
    *,
    signals: Sequence[str] = ALL_SIGNALS,
    index: Index | None = None,
    embedder: Embedder | None = None,
    alias: str = llm_module.DEFAULT_ALIAS,
    gateway: Any = None,  # noqa: ANN401 - a Gateway (tests pass a fake)
    cache: llm_module.Cache | None = None,
    source: str = "claims-file",
    llm_result: LlmResult | None = None,
) -> Collected:
    headers: list[str] = context["headers"]
    rows: list[list[str]] = context["sample_rows"]
    targets = [f.name for f in dictionary.fields]
    timings: dict[str, float] = {}
    samples = [[r[i] for r in rows if i < len(r)] for i in range(len(headers))]
    texts = [column_text(h, s) for h, s in zip(headers, samples, strict=True)]

    t0 = time.perf_counter()
    heur = [heuristics.column_scores(h, targets) for h in headers]
    timings["heuristics"] = _ms(t0)

    retrievals: list[Any] = [None] * len(headers)
    retrieval_error: str | None = None
    if "retrieval" in signals:
        if index is None or embedder is None:
            raise ValueError("retrieval needs an index and an embedder")
        t0 = time.perf_counter()
        try:
            vectors = embedder.embed(texts, "query")
            retrievals = [retrieve(index, v, targets) for v in vectors]
        except GatewayError as exc:
            # A remote embedder (the light profile's Gemini) is down or rate-limited: like a
            # failed model call, decide with the other signals. A local model that's
            # missing or tampered with still fails closed (ModelUnavailable isn't caught).
            retrieval_error = type(exc).__name__
            retrievals = [None] * len(headers)
        timings["retrieval"] = _ms(t0)

    result = llm_result
    if "llm" in signals and result is None:
        t0 = time.perf_counter()
        result = llm_module.suggest(context, dictionary, alias=alias, gateway=gateway,
                                    cache=cache, source=source)  # fmt: skip
        timings["llm"] = result.latency_ms if not result.cached else _ms(t0)
    votes = result.votes if result is not None and "llm" in signals else {}
    withheld = result.withheld if result is not None and "llm" in signals else []
    active = list(signals)
    if "llm" in active and (result is None or result.error):
        active.remove("llm")  # the call failed: decide with the other signals
    if retrieval_error is not None:
        active.remove("retrieval")
    sigs = [ColumnSignals(heur[i], retrievals[i], votes.get(i)) for i in range(len(headers))]
    return Collected(headers, targets, sigs, active, withheld, result, texts, timings,
                     retrieval_error)  # fmt: skip


def decide(c: Collected, alias: str, weights: dict[str, float] | None = None) -> PipelineResult:
    config = config_name(c.active, alias)
    suggestions = assign(c.headers, c.signals, c.targets, c.active,
                         weights if weights is not None else weights_for(config),
                         withheld=c.withheld)  # fmt: skip
    for s in suggestions:
        if s.decision != "withheld":
            sig = c.signals[s.column]
            s.reason = explain(s, sig.heuristic, sig.vote, sig.retrieval)
    if c.llm is not None and c.llm.error:
        config += " (model call failed)"
    if c.retrieval_error:
        config += " (retrieval unavailable)"
    return PipelineResult(config, suggestions, c.llm, c.timings_ms, c.texts)


def run(
    context: dict[str, Any],
    dictionary: Dictionary,
    *,
    signals: Sequence[str] = ALL_SIGNALS,
    index: Index | None = None,
    embedder: Embedder | None = None,
    alias: str = llm_module.DEFAULT_ALIAS,
    gateway: Any = None,  # noqa: ANN401 - a Gateway (tests pass a fake)
    cache: llm_module.Cache | None = None,
    source: str = "claims-file",
) -> PipelineResult:
    """Collect every signal for the file and combine them into suggestions."""
    collected = collect(context, dictionary, signals=signals, index=index, embedder=embedder,
                        alias=alias, gateway=gateway, cache=cache, source=source)  # fmt: skip
    return decide(collected, alias)


def explain(
    s: Suggestion,
    heur: dict[str, float],
    vote: Vote | None,
    retrieval: ColumnRetrieval | None,
) -> str:
    """A short reason from each signal that had something to say (no values)."""
    target = s.target or (s.candidates[0][0] if s.candidates else "")
    parts = []
    if s.decision == "abstain":
        parts.append("Not sure enough to suggest anything.")
    elif s.decision == "ambiguous":
        top = ", ".join(f"{t} ({p:.2f})" for t, p in s.candidates[:2])
        parts.append(f"Two candidates are too close to call: {top}.")
    if target in heur:
        parts.append(heuristics.reason(s.header, target))
    if retrieval is not None:
        best = next((h for h in retrieval.hits if h.kind == "approved"), None)
        if best is not None and best.target == target and best.similarity >= 0.9:
            parts.append(f"Like a previously approved column ({best.similarity:.2f}).")
        elif retrieval.field_sim.get(target, 0.0) == max(retrieval.field_sim.values(), default=-1):
            parts.append("Closest dictionary field by meaning.")
    if vote is not None:
        if vote.target == target:
            parts.append(f"Model: {vote.reason}" if vote.reason else "The model agrees.")
        else:
            parts.append(f"The model suggested {vote.target} ({vote.confidence:.2f}).")
    return " ".join(p for p in parts if p)[:500]


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)
