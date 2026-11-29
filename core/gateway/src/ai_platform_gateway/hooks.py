"""Call hooks.

- **Before each completion** (``before_call``): a callback may refuse the call by raising
  ``CallRefused`` (the demo's usage caps do this, ADR 0008). It runs before guardrails, so
  a call the guard itself makes (the LLM injection classifier) is checked too.
- **After each call** (``on_call_complete``), used by ``ai_platform_observability`` for
  llm_calls, metrics and LangSmith:

Each callback receives a :class:`CallRecord` after every ``complete``/``embed`` call,
successful or not. Callbacks must be fast; exceptions are logged and swallowed so a
broken hook can never fail a model call.

``CallRecord`` carries no prompt or response text by default. Only when a consumer
opts in with ``set_capture_content(True)`` (observability does this when
``LANGSMITH_LOG_CONTENT=true``) is ``CallRecord.content`` filled; the consumer must run
it through its redaction hook before sending it anywhere.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from ai_platform_gateway.types import AttemptRecord


class CallContent(BaseModel):
    """Prompt and response text of one call. Only present when capture is enabled."""

    system: str | None = None
    messages: list[dict[str, str]] = Field(default_factory=list)  # {"role", "content"}
    output: str | None = None


class CallRecord(BaseModel):
    """Everything known about one gateway call. No text unless capture is enabled."""

    request_id: str
    operation: Literal["complete", "embed"]
    alias: str
    provider: str | None
    model: str | None
    status: Literal["ok", "error"]
    error_type: str | None = None
    attempts: int
    fallback_used: bool
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    latency_ms: float
    metadata: dict[str, Any] = Field(default_factory=dict)
    attempt_records: list[AttemptRecord] = Field(default_factory=list)
    tenant_id: str | None = None
    user_id: str | None = None
    product: str | None = None
    content: CallContent | None = Field(default=None, repr=False)


CallHook = Callable[[CallRecord], None]


class CallRefused(Exception):  # noqa: N818 - a refusal, not an error in the gateway
    """Raised by a ``before_call`` hook to refuse a call (for example a usage cap).

    Deliberately **not** a ``GatewayError``: no provider is tried, guardrails don't turn
    it into a blocked call, and callers that fall back on provider errors don't swallow it.
    ``message`` is safe to show to the person who made the request.
    """

    @property
    def message(self) -> str:
        return str(self)


@dataclass(frozen=True)
class PreCall:
    """What a ``before_call`` hook knows about a completion that's about to run."""

    alias: str
    max_tokens: int
    input_chars: int  # prompt + system, before masking
    metadata: dict[str, Any]


PreCallHook = Callable[[PreCall], None]

before_call: list[PreCallHook] = []
"""Append callables here to check every completion before it runs; raise
``CallRefused`` to refuse it. Unlike ``on_call_complete``, exceptions propagate."""

on_call_complete: list[CallHook] = []
"""Append callables here to observe every gateway call."""

_capture = {"enabled": False}


def set_capture_content(enabled: bool) -> None:
    """Opt in (or out) to receiving prompt/response text in ``CallRecord.content``."""
    _capture["enabled"] = enabled


def capture_content() -> bool:
    """Whether hooks currently receive prompt/response text."""
    return _capture["enabled"]
