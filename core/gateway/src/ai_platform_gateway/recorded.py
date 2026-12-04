"""Record real provider responses once, replay them in CI (no network, no keys).

    # re-record (manual workflow, real keys): wrap the real provider
    RecordingProvider(GeminiProvider(), directory)
    # CI: answer from the recording; a request nobody recorded fails loudly
    ReplayProvider("gemini", directory)

A request is matched by a hash of what the model sees (model, system text, messages, tool
specs, ``tool_choice``, ``max_tokens``, ``temperature``). Provider extras are left out of the
hash, so a recording does not depend on opaque signatures; they are replayed as recorded.
Several recordings of the same request are replayed in order, the last one repeating.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ai_platform_gateway.errors import InvalidRequest
from ai_platform_gateway.providers.base import (
    BaseProvider,
    CompletionRequest,
    EmbeddingRequest,
    Provider,
    ProviderCompletion,
    ProviderEmbedding,
)
from ai_platform_gateway.types import ToolCall


class ReplayMiss(InvalidRequest):
    """No recording matches this request. Not retried and not failed over: re-record."""


def request_key(request: CompletionRequest) -> str:
    """A stable hash of everything the model is shown."""
    doc: dict[str, Any] = {
        "model": request.model, "system": request.system, "max_tokens": request.max_tokens,
        "temperature": request.temperature, "tool_choice": request.tool_choice,
        "tools": [t.model_dump() for t in request.tools],
        "messages": [
            {"role": m.role, "content": m.text(), "tool_call_id": m.tool_call_id,
             "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.raw_arguments}
                            for c in m.tool_calls]}
            for m in request.messages
        ],
    }  # fmt: skip
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()


def _dump(done: ProviderCompletion) -> dict[str, Any]:
    return {"text": done.text, "input_tokens": done.input_tokens,
            "output_tokens": done.output_tokens, "finish_reason": done.finish_reason,
            "tool_calls": [c.model_dump() for c in done.tool_calls]}  # fmt: skip


def _load(raw: Mapping[str, Any]) -> ProviderCompletion:
    return ProviderCompletion(
        text=raw["text"], input_tokens=raw["input_tokens"], output_tokens=raw["output_tokens"],
        finish_reason=raw["finish_reason"],
        tool_calls=tuple(ToolCall.model_validate(c) for c in raw["tool_calls"]),
    )  # fmt: skip


class RecordingProvider(BaseProvider):
    """Calls the real provider and appends each response to ``<directory>/<name>.jsonl``."""

    def __init__(self, inner: Provider, directory: Path) -> None:
        self.inner = inner
        self.name = inner.name
        self.path = directory / f"{inner.name}.jsonl"
        directory.mkdir(parents=True, exist_ok=True)

    def missing_env(self, environ: Mapping[str, str] | None = None) -> list[str]:
        return self.inner.missing_env(environ)

    def complete(self, request: CompletionRequest) -> ProviderCompletion:
        done = self.inner.complete(request)
        line = json.dumps({"key": request_key(request), "response": _dump(done)}, sort_keys=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return done

    def embed(self, request: EmbeddingRequest) -> ProviderEmbedding:
        return self.inner.embed(request)


class ReplayProvider(BaseProvider):
    """Answers from ``<directory>/<name>.jsonl``; needs no keys."""

    def __init__(self, name: str, directory: Path) -> None:
        self.name = name
        self._by_key: dict[str, list[dict[str, Any]]] = {}
        self._used: dict[str, int] = {}
        path = directory / f"{name}.jsonl"
        if path.exists():
            for line in path.read_text("utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    self._by_key.setdefault(row["key"], []).append(row["response"])

    def __len__(self) -> int:
        return sum(len(v) for v in self._by_key.values())

    def complete(self, request: CompletionRequest) -> ProviderCompletion:
        key = request_key(request)
        rows = self._by_key.get(key)
        if not rows:
            raise ReplayMiss(
                f"no recorded {self.name} response for this request ({key[:12]}); "
                "re-record the fixtures",
                provider=self.name,
            )
        i = self._used.get(key, 0)
        self._used[key] = i + 1
        return _load(rows[min(i, len(rows) - 1)])
