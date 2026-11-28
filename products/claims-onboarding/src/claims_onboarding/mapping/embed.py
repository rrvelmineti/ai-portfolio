"""Local sentence embeddings for mapping retrieval (ADR 0014).

``intfloat/multilingual-e5-small`` (MIT), int8 ONNX, pinned to one Hub revision and
checked file by file against pinned sizes and SHA-256 hashes before use, with the same
rules and downloader as the guardrails classifier (``scripts/download_guard_model.py``):
data files only (ONNX graph, ``tokenizer.json``), no pickles, no remote code. This module
never downloads.

e5 expects a prefix on every input:

- ``query:`` for the thing being looked up, and for **symmetric** comparisons (a client
  column against an approved client column: both sides are the same kind of text);
- ``passage:`` for the documents being searched (the dictionary's field descriptions).

So a column is embedded as a query; dictionary fields as passages; approved examples,
which are columns too, as queries (see ``mapping.retrieval``).
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Literal, Protocol

from ai_platform_guardrails.injection.ml import ModelFile, ModelSpec, model_dir, verify_files

Kind = Literal["query", "passage"]
DIM = 384
MAX_TOKENS = 128  # headers plus a sample shape are short

E5_SMALL = ModelSpec(
    name="multilingual-e5-small",
    repo="intfloat/multilingual-e5-small",
    revision="614241f622f53c4eeff9890bdc4f31cfecc418b3",
    model_file="onnx/model_qint8_avx512_vnni.onnx",
    tokenizer_file="onnx/tokenizer.json",
    config_file="onnx/config.json",
    injection_label="",  # not a classifier: unused
    files=(
        ModelFile("onnx/model_qint8_avx512_vnni.onnx",
                  "dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88", 118346824),
        ModelFile("onnx/tokenizer.json",
                  "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39", 17082730),
        # The model card: it carries the MIT licence (the repo has no separate LICENSE).
        ModelFile("README.md",
                  "0038de97aee16258cecbad7ffda4b4febd6953e747a00e0ddbc8e6ed241e9c1c", 497538),
    ),
)  # fmt: skip


class Embedder(Protocol):
    """Anything that turns texts into unit-length vectors of ``dim`` floats."""

    name: str
    dim: int

    def embed(self, texts: Sequence[str], kind: Kind) -> list[list[float]]: ...


class OnnxEmbedder:
    """e5-small on ONNX Runtime (CPU): mean pooling over tokens, then L2 normalisation."""

    def __init__(self, directory: Path | None = None, *, verify: bool = True) -> None:
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        spec = E5_SMALL
        self.name = f"{spec.name}@{spec.revision[:7]}"
        self.dim = DIM
        root = directory or model_dir(spec)
        if verify:
            verify_files(spec, root)
        opts = ort.SessionOptions()
        threads = os.environ.get("MAPPING_EMBED_THREADS", "")
        opts.intra_op_num_threads = int(threads) if threads.isdigit() else 0
        opts.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(root / spec.model_file), opts, providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in self._session.get_inputs()}
        self._tokenizer = Tokenizer.from_file(str(root / spec.tokenizer_file))
        self._tokenizer.enable_truncation(MAX_TOKENS)
        self._tokenizer.enable_padding()
        self._np = np

    def embed(self, texts: Sequence[str], kind: Kind) -> list[list[float]]:
        if not texts:
            return []
        np = self._np
        encoded = self._tokenizer.encode_batch([f"{kind}: {t}" for t in texts])
        ids = np.array([e.ids for e in encoded], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self._inputs:
            feed["token_type_ids"] = np.zeros_like(ids)
        hidden = self._session.run(None, feed)[0]
        pooled = (hidden * mask[..., None]).sum(axis=1) / mask.sum(axis=1, keepdims=True)
        unit = pooled / np.linalg.norm(pooled, axis=1, keepdims=True)
        return [[float(x) for x in row] for row in unit]


class GatewayEmbedder:
    """Gemini embeddings through the model gateway: the **light** deployment profile
    (``MAPPING_EMBEDDER=gemini``, ADR 0008). No local model in memory.

    - Same size as e5 (384, Gemini's Matryoshka cut), so ``mapping_examples`` is unchanged;
      vectors are re-normalised because a cut vector isn't unit length.
    - Only what e5 sees leaves the machine: readable headers and masked value *shapes*,
      never values. That text is already masked, so the gateway's PII pass is off for it.
    - Gemini's OpenAI-compatible endpoint has no query/passage task types; ``kind`` is
      ignored. Examples record the embedder's name, and retrieval only compares vectors
      from the same embedder.
    """

    def __init__(self, alias: str = "gemini-embed-384", dim: int = DIM) -> None:
        self.alias, self.dim = alias, dim
        self.name = f"gateway:{alias}"

    def embed(self, texts: Sequence[str], kind: Kind) -> list[list[float]]:  # noqa: ARG002
        if not texts:
            return []
        from ai_platform_gateway import embed

        result = embed(list(texts), self.alias, pii="off",
                       pii_reason="column headers and masked value shapes only, no values",
                       metadata={"purpose": "mapping_retrieval"})  # fmt: skip
        out = []
        for v in result.vectors:
            norm = sum(x * x for x in v) ** 0.5 or 1.0
            out.append([x / norm for x in v])
        return out


_override: Embedder | None = None


def set_embedder(embedder: Embedder | None) -> None:
    """Replace the embedder (tests use a fake). ``None`` restores the ONNX model."""
    global _override
    _override = embedder


def embedder_kind() -> str:
    """``MAPPING_EMBEDDER``: ``e5`` (default, local ONNX) or ``gemini`` (light profile)."""
    kind = (os.environ.get("MAPPING_EMBEDDER") or "e5").strip().lower()
    if kind not in ("e5", "gemini"):
        raise ValueError("MAPPING_EMBEDDER must be 'e5' or 'gemini'")
    return kind


@lru_cache(maxsize=1)
def _default() -> Embedder:
    return GatewayEmbedder() if embedder_kind() == "gemini" else OnnxEmbedder()


def get_embedder() -> Embedder:
    """The active embedder. Raises ``ModelUnavailable`` if the model files are missing or
    don't match their pins (fail closed: no retrieval without the verified model)."""
    return _override if _override is not None else _default()
