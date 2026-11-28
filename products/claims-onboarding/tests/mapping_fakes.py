"""Test doubles for mapping: a deterministic embedder, a scripted model, a fake classifier."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Sequence
from typing import Any

from ai_platform_gateway.testing import FakeProvider, completion, fake_gateway
from ai_platform_guardrails.injection.ml import ClassifierScore


class FakeEmbedder:
    """Bag of words hashed into 384 dimensions, unit length: same words -> same vector."""

    name = "fake-embedder"
    dim = 384

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []

    def embed(self, texts: Sequence[str], kind: Any) -> list[list[float]]:  # noqa: ANN401
        self.calls.append((kind, list(texts)))
        out = []
        for t in texts:
            v = [0.0] * self.dim
            for w in re.findall(r"[a-z0-9]+", t.lower()):
                v[int(hashlib.sha256(w.encode()).hexdigest(), 16) % self.dim] += 1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out


class KeywordClassifier:
    """Scores 0.99 when the text says 'ignore', else 0.01 (stands in for the ONNX model)."""

    name = "keyword-classifier"

    def score(self, text: str) -> ClassifierScore:
        return ClassifierScore(0.99 if "ignore" in text.lower() else 0.01, 1, False)


def answer(
    columns: Sequence[tuple[int, str, float]], reason: str = "Header and samples fit."
) -> str:
    return json.dumps({"columns": [{"column": i, "target": t, "confidence": c, "reason": reason}
                                   for i, t, c in columns]})  # fmt: skip


def scripted_gateway(
    make_answer: Callable[[list[dict[str, Any]]], str],
) -> tuple[Any, FakeProvider]:
    """A gateway whose model answers by looking at the columns it was sent."""
    provider = FakeProvider("groq", ["unused"])

    def complete(request: Any) -> Any:  # noqa: ANN401
        provider.requests.append(request)
        text = request.messages[-1].text()
        payload = text[text.index("{") : text.rindex("}") + 1]
        return completion(make_answer(json.loads(payload)["columns"]), 1500, 400)

    provider.complete = complete  # type: ignore[method-assign]
    return fake_gateway({"groq": provider}), provider
