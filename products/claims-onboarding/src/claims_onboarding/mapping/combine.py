"""Combine heuristics, retrieval and the model into one calibrated suggestion per column.

For every (column, target) pair, including ``unmapped``, a few features are computed from
the signals that are switched on. A logistic model turns them into P(this target is
right). The weights are fitted on clients 1-10 only (``mapping.evaluate --fit``, leave one
client out for the reported numbers) and stored in ``calibration.json``, one set per
configuration (and per model alias where the model is used). The held-out clients 11-13
are never used for fitting.

Then a one-to-one assignment (each dictionary field at most once; ``unmapped`` any number
of times), best pairs first. A column **abstains** when its probability is below 0.5, and
is **ambiguous** (also no suggestion, candidates shown) when the runner-up is within 0.15:
the old app's thresholds, now on calibrated probabilities.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from claims_onboarding.mapping.heuristics import ABSTAIN_BELOW, AMBIGUOUS_GAP
from claims_onboarding.mapping.llm import Vote
from claims_onboarding.mapping.retrieval import UNMAPPED, ColumnRetrieval

CALIBRATION_PATH = Path(__file__).with_name("calibration.json")
SIGNALS = ("heuristics", "retrieval", "llm")
FEATURES = (
    "bias", "h", "h_top", "h_none", "is_unmapped",           # heuristics
    "fs", "fs_margin", "fs_top", "fs_unmapped", "ex", "ex_top", "no_examples",  # retrieval
    "llm_conf", "llm_pick", "llm_other",                     # model
)  # fmt: skip
USES = {
    "heuristics": {"bias", "h", "h_top", "h_none", "is_unmapped"},
    "retrieval": {"fs", "fs_margin", "fs_top", "fs_unmapped", "ex", "ex_top", "no_examples"},
    "llm": {"llm_conf", "llm_pick", "llm_other"},
}


def config_name(signals: Sequence[str], alias: str | None = None) -> str:
    """``heuristics``, ``heuristics+retrieval``, ``heuristics+llm:groq-oss``..."""
    name = "+".join(s for s in SIGNALS if s in signals)
    return f"{name}:{alias}" if "llm" in signals and alias else name


@dataclass(frozen=True)
class ColumnSignals:
    heuristic: dict[str, float]  # target -> score (matches only)
    retrieval: ColumnRetrieval | None
    vote: Vote | None
    voted_elsewhere: bool = False  # the model answered for this column with another target


def features(sig: ColumnSignals, target: str, active: Sequence[str]) -> dict[str, float]:
    f = dict.fromkeys(FEATURES, 0.0)
    f["bias"] = 1.0
    unmapped = target == UNMAPPED
    f["is_unmapped"] = float(unmapped)
    best_h = max(sig.heuristic.values(), default=0.0)
    if not unmapped:
        f["h"] = sig.heuristic.get(target, 0.0)
        f["h_top"] = float(f["h"] >= ABSTAIN_BELOW and f["h"] == best_h)
    else:
        f["h_none"] = float(best_h < ABSTAIN_BELOW)
    r = sig.retrieval
    if "retrieval" in active and r is not None:
        if not unmapped and r.field_sim:
            fs = r.field_sim.get(target, 0.0)
            others = [s for t, s in r.field_sim.items() if t != target]
            f["fs"] = fs
            f["fs_margin"] = fs - max(others, default=0.0)
            f["fs_top"] = float(f["fs_margin"] > 0)
        elif unmapped and r.field_sim:
            f["fs_unmapped"] = max(r.field_sim.values())  # low: no field fits the column
        if r.approved_sim:
            f["ex"] = r.approved_sim.get(target, 0.0)
            f["ex_top"] = float(f["ex"] > 0 and f["ex"] == max(r.approved_sim.values()))
        else:
            f["no_examples"] = 1.0  # a new tenant: nothing approved yet
    if "llm" in active and sig.vote is not None:
        if sig.vote.target == target:
            f["llm_conf"], f["llm_pick"] = sig.vote.confidence, 1.0
        else:
            f["llm_other"] = 1.0
    used = set().union(*(USES[s] for s in active))
    return {k: (v if k in used else 0.0) for k, v in f.items()}


def sigmoid(z: float) -> float:
    return 1 / (1 + math.exp(-z)) if z >= 0 else math.exp(z) / (1 + math.exp(z))


def probability(weights: Mapping[str, float], feats: Mapping[str, float]) -> float:
    return sigmoid(sum(weights.get(k, 0.0) * v for k, v in feats.items()))


def fit(rows: Sequence[tuple[Mapping[str, float], int]], *, l2: float = 0.01,
        iterations: int = 50) -> dict[str, float]:  # fmt: skip
    """L2-regularised logistic regression by Newton's method (IRLS); small and exact."""
    import numpy as np

    keys = [k for k in FEATURES if any(r[0].get(k) for r in rows)]
    x = np.array([[r[0].get(k, 0.0) for k in keys] for r in rows], dtype=float)
    y = np.array([r[1] for r in rows], dtype=float)
    reg = np.full(len(keys), l2 * len(rows))
    reg[keys.index("bias")] = 0.0  # the intercept isn't penalised
    w = np.zeros(len(keys))
    for _ in range(iterations):
        p = 1 / (1 + np.exp(-np.clip(x @ w, -30, 30)))
        grad = x.T @ (p - y) + reg * w
        hess = (x.T * (p * (1 - p))) @ x + np.diag(reg) + 1e-9 * np.eye(len(keys))
        step = np.linalg.solve(hess, grad)
        w -= step
        if float(np.abs(step).max()) < 1e-8:
            break
    return {k: round(float(v), 5) for k, v in zip(keys, w, strict=True)}


@cache
def _calibration() -> dict[str, dict[str, float]]:
    if not CALIBRATION_PATH.is_file():
        return {}
    data: dict[str, Any] = json.loads(CALIBRATION_PATH.read_text("utf-8"))
    return {k: v for k, v in data["weights"].items()}


def weights_for(config: str) -> dict[str, float]:
    """Fitted weights for a configuration; a model alias without its own falls back to
    another alias's weights for the same signals (noted in the run's config)."""
    table = _calibration()
    if config in table:
        return table[config]
    base = config.split(":", 1)[0]
    if base in table:
        return table[base]
    for name in sorted(table):  # another alias fitted for the same signals
        if name.startswith(base + ":"):
            return table[name]
    raise KeyError(f"no calibration for {config!r}: run python -m claims_onboarding.mapping."
                   "evaluate --fit")  # fmt: skip


WITHHELD_REASON = ("The header looks like instructions (injection check), so it was not sent "
                   "to the model. Map it by hand.")  # fmt: skip


@dataclass
class Suggestion:
    column: int
    header: str
    decision: str  # "suggest" | "abstain" | "ambiguous" | "withheld"
    target: str | None
    confidence: float
    candidates: list[tuple[str, float]] = field(default_factory=list)  # top 3
    reason: str = ""
    sources: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "column": self.column, "header": self.header, "decision": self.decision,
            "target": self.target, "confidence": round(self.confidence, 3),
            "candidates": [[t, round(p, 3)] for t, p in self.candidates],
            "reason": self.reason, "sources": self.sources,
        }  # fmt: skip


def assign(headers: Sequence[str], signals: Sequence[ColumnSignals], targets: Sequence[str],
           active: Sequence[str], weights: Mapping[str, float], *,
           withheld: Sequence[int] = ()) -> list[Suggestion]:  # fmt: skip
    """Score every pair, assign one-to-one (best first), then abstain where unsure."""
    options = [*targets, UNMAPPED]
    probs: list[dict[str, float]] = []
    for i, sig in enumerate(signals):
        row = {} if i in withheld else {t: probability(weights, features(sig, t, active))
                                        for t in options}  # fmt: skip
        probs.append(row)
    pairs = sorted(((p, i, t) for i, row in enumerate(probs) for t, p in row.items()),
                   key=lambda x: -x[0])  # fmt: skip
    chosen: dict[int, tuple[str, float]] = {}
    taken: set[str] = set()
    for p, i, t in pairs:
        if i in chosen or (t in taken and t != UNMAPPED):
            continue
        chosen[i] = (t, p)
        if t != UNMAPPED:
            taken.add(t)
    out = []
    for i, header in enumerate(headers):
        if i in withheld:
            out.append(Suggestion(i, header, "withheld", None, 0.0, reason=WITHHELD_REASON))
            continue
        ranked = sorted(probs[i].items(), key=lambda x: -x[1])
        target, p = chosen.get(i, (UNMAPPED, 0.0))
        runner = max((q for t, q in ranked if t != target), default=0.0)
        if p < ABSTAIN_BELOW:
            decision = "abstain"
        elif p - runner < AMBIGUOUS_GAP:
            decision = "ambiguous"
        else:
            decision = "suggest"
        suggested = target if decision == "suggest" else None
        sources = _sources(signals[i], target, active)
        out.append(Suggestion(i, header, decision, suggested, p, ranked[:3], sources=sources))
    return out


def _sources(sig: ColumnSignals, target: str, active: Sequence[str]) -> dict[str, Any]:
    src: dict[str, Any] = {"heuristic": round(sig.heuristic.get(target, 0.0), 3)}
    if "retrieval" in active and sig.retrieval is not None:
        r = sig.retrieval
        src["field_similarity"] = round(r.field_sim.get(target, 0.0), 3)
        src["approved_similarity"] = round(r.approved_sim.get(target, 0.0), 3)
    if "llm" in active and sig.vote is not None:
        src["model"] = {"target": sig.vote.target, "confidence": round(sig.vote.confidence, 3)}
    return src
