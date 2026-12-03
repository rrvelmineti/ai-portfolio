"""The tool-calling loop: ask, run the tools the model names, ask again, until it answers.

Rules (ADR 0035):

* **One provider per attempt.** Every round of an attempt goes to the same provider. If it
  fails in any round, the whole question restarts from the beginning on the next provider
  of the alias's chain. Provider extras (Gemini's thought signatures) are never sent to a
  different provider.
* **Tool arguments are validated** against each tool's JSON Schema. A malformed call gets
  one corrective message per attempt; a second malformed call drops the attempt (and
  restarts on the next provider). When every provider has been dropped the answer fails
  with :class:`ToolLoopFailed`.
* **Bounded:** at most ``max_rounds`` rounds of tool calls, then one final call with tools
  switched off.
* The model never does the product's arithmetic: it only calls the tools it is given.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from ai_platform_common.context import current_request_id
from ai_platform_common.logging import get_logger

from ai_platform_gateway.errors import (
    GatewayError,
    GuardrailBlocked,
    GuardrailError,
    InvalidRequest,
    PolicyViolation,
    ToolLoopFailed,
)
from ai_platform_gateway.gateway import Gateway, get_gateway
from ai_platform_gateway.guards import InjectionMode, PiiMode
from ai_platform_gateway.tools import validate_call
from ai_platform_gateway.types import CompletionResult, Message, ToolCall, ToolSpec

log = get_logger("ai_platform_gateway")

# Errors that restarting on another provider cannot fix: raise them straight away.
_FINAL = (InvalidRequest, GuardrailBlocked, GuardrailError, PolicyViolation)


class ToolError(Exception):
    """Raised by a tool executor for a bad request (unknown card...). The text goes to the model."""


@dataclass(frozen=True)
class ToolTrace:
    """One tool call that ran: what the model asked for and what the tool returned."""

    round: int
    name: str
    arguments: dict[str, Any]
    result: str
    ok: bool


@dataclass
class ProviderStats:
    """Counters for one provider across answers (feeds the eval comparison table)."""

    attempts: int = 0
    answered: int = 0
    dropped: int = 0  # attempts abandoned (the question restarted elsewhere)
    model_calls: int = 0
    tool_rounds: int = 0
    corrective_retries: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    cost_unknown: bool = False
    call_latencies_ms: list[float] = field(default_factory=list)
    answer_latencies_ms: list[float] = field(default_factory=list)


@dataclass
class LoopStats:
    """Per-provider counters; pass one object to many :func:`run_tool_loop` calls."""

    by_provider: dict[str, ProviderStats] = field(default_factory=dict)

    def of(self, provider: str) -> ProviderStats:
        return self.by_provider.setdefault(provider, ProviderStats())


@dataclass(frozen=True)
class ToolLoopResult:
    """The answer plus how it was reached."""

    text: str
    provider: str
    model: str
    tool_rounds: int
    model_calls: int
    corrective_retries: dict[str, int]  # provider -> corrective messages sent for this answer
    restarts: list[tuple[str, str]]  # (provider dropped, why), in order
    trace: list[ToolTrace]
    input_tokens: int
    output_tokens: int
    cost_usd: float | None  # None when any call's price is unknown
    latency_ms: float  # wall clock for the whole answer, restarts included
    call_latencies_ms: list[float]
    request_id: str


class _Dropped(Exception):
    """Internal: this provider's attempt is abandoned; carry the reason."""


@dataclass
class _Tally:
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float | None = 0.0
    model_calls: int = 0
    latencies: list[float] = field(default_factory=list)

    def add(self, r: CompletionResult) -> None:
        self.input_tokens += r.input_tokens
        self.output_tokens += r.output_tokens
        self.cost = None if self.cost is None or r.cost_usd is None else self.cost + r.cost_usd
        self.model_calls += 1
        self.latencies.append(r.latency_ms)

    def merge(self, other: _Tally) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cost = None if self.cost is None or other.cost is None else self.cost + other.cost
        self.model_calls += other.model_calls
        self.latencies += other.latencies


def chain_providers(gateway: Gateway, alias: str) -> list[str]:
    """The providers of ``alias``'s chain, in order, each once."""
    seen: list[str] = []
    for entry in gateway.config.chain(alias):
        if entry.provider not in seen:
            seen.append(entry.provider)
    return seen


def _result_text(value: Any) -> str:  # noqa: ANN401
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)


def run_tool_loop(
    prompt: str,
    *,
    tools: Sequence[ToolSpec],
    execute: Callable[[ToolCall], Any],
    model: str = "default",
    system: str | None = None,
    max_rounds: int = 4,
    max_tokens: int = 1024,
    temperature: float = 0.0,
    timeout_s: float = 30,
    metadata: dict[str, Any] | None = None,
    request_id: str | None = None,
    pii: PiiMode = "mask",
    injection: InjectionMode = "block",
    gateway: Gateway | None = None,
    stats: LoopStats | None = None,
) -> ToolLoopResult:
    """Answer ``prompt`` using ``tools``. ``execute`` runs one validated call and returns a
    JSON-serialisable result (raise :class:`ToolError` to tell the model its request was bad)."""
    gw = gateway or get_gateway()
    rid = request_id or current_request_id() or str(uuid.uuid4())
    book = stats if stats is not None else LoopStats()
    start = time.perf_counter()
    tally = _Tally()
    restarts: list[tuple[str, str]] = []
    retries: dict[str, int] = {}
    for provider in chain_providers(gw, model):
        sp = book.of(provider)
        sp.attempts += 1
        trace: list[ToolTrace] = []
        mine = _Tally()
        box: dict[str, int] = {"rounds": 0, "retries": 0}
        reason: str | None = None
        try:
            final = _attempt(
                gw, provider, prompt, tools, execute, trace, mine, box,
                model=model, system=system, max_rounds=max_rounds, max_tokens=max_tokens,
                temperature=temperature, timeout_s=timeout_s, metadata=metadata, rid=rid,
                pii=pii, injection=injection,
            )  # fmt: skip
        except _Dropped as why:
            reason = str(why)
        except GatewayError as exc:
            if isinstance(exc, _FINAL):
                _book(sp, mine, box)
                tally.merge(mine)
                sp.dropped += 1
                raise
            reason = type(exc).__name__
        _book(sp, mine, box)
        tally.merge(mine)
        if reason is not None:
            sp.dropped += 1
            restarts.append((provider, reason))
            log.warning("gateway.tool_loop_restart",
                        extra={"fields": {"request_id": rid, "provider": provider,
                                          "reason": reason}})  # fmt: skip
            continue
        retries[provider] = box["retries"]
        latency = round((time.perf_counter() - start) * 1000, 2)
        sp.answered += 1
        sp.answer_latencies_ms.append(latency)
        result = ToolLoopResult(
            text=final.text, provider=final.provider, model=final.model,
            tool_rounds=box["rounds"], model_calls=tally.model_calls,
            corrective_retries=retries, restarts=restarts, trace=trace,
            input_tokens=tally.input_tokens, output_tokens=tally.output_tokens,
            cost_usd=tally.cost, latency_ms=latency, call_latencies_ms=tally.latencies,
            request_id=rid,
        )  # fmt: skip
        log.info("gateway.tool_loop", extra={"fields": {
            "request_id": rid, "alias": model, "provider": result.provider,
            "tool_rounds": result.tool_rounds, "model_calls": result.model_calls,
            "corrective_retries": box["retries"], "restarts": [p for p, _ in restarts],
            "input_tokens": result.input_tokens, "output_tokens": result.output_tokens,
            "cost_usd": result.cost_usd, "latency_ms": latency,
        }})  # fmt: skip
        return result
    raise ToolLoopFailed(model, restarts)


def _book(sp: ProviderStats, mine: _Tally, box: dict[str, int]) -> None:
    """Add one attempt's calls, tokens and cost to the provider's counters."""
    sp.model_calls += mine.model_calls
    sp.tool_rounds += box["rounds"]
    sp.corrective_retries += box["retries"]
    sp.input_tokens += mine.input_tokens
    sp.output_tokens += mine.output_tokens
    if mine.cost is None:
        sp.cost_unknown = True
    else:
        sp.cost_usd += mine.cost
    sp.call_latencies_ms += mine.latencies


def _attempt(
    gw: Gateway,
    provider: str,
    prompt: str,
    tools: Sequence[ToolSpec],
    execute: Callable[[ToolCall], Any],
    trace: list[ToolTrace],
    mine: _Tally,
    box: dict[str, int],
    *,
    model: str,
    system: str | None,
    max_rounds: int,
    max_tokens: int,
    temperature: float,
    timeout_s: float,
    metadata: dict[str, Any] | None,
    rid: str,
    pii: PiiMode,
    injection: InjectionMode,
) -> CompletionResult:
    """One provider, one full run from the user's question. ``box`` counts rounds/retries."""
    messages: list[Message] = [Message(role="user", content=prompt)]
    first = True
    while True:
        last_chance = box["rounds"] >= max_rounds
        result = gw.complete(
            messages, model, system=system, max_tokens=max_tokens, temperature=temperature,
            timeout_s=timeout_s, metadata=metadata, request_id=rid, pii=pii,
            # the user's text was scanned on the first call; later rounds add only the
            # product's own tool results
            injection=injection if first else "off",
            tools=tools, tool_choice="none" if last_chance else "auto",
            only_providers=[provider],
        )  # fmt: skip
        first = False
        mine.add(result)
        if not result.tool_calls:
            if not result.text.strip():
                raise _Dropped("empty_answer")
            return result
        if last_chance:
            raise _Dropped("tool_rounds_exceeded")
        problems = {tc.id: validate_call(tc, tools) for tc in result.tool_calls}
        messages.append(Message(role="assistant", content=result.text,
                                tool_calls=result.tool_calls))  # fmt: skip
        if any(problems.values()):
            if box["retries"] >= 1:
                raise _Dropped("malformed_tool_call")
            box["retries"] += 1
            for tc in result.tool_calls:
                bad = problems[tc.id]
                note = (
                    "invalid call, nothing ran: "
                    + "; ".join(bad)
                    + ". Call the tool again with valid arguments."
                    if bad
                    else "not run because another call in this turn was invalid; call it again."
                )
                messages.append(Message(role="tool", tool_call_id=tc.id,
                                        content=json.dumps({"error": note})))  # fmt: skip
            continue
        box["rounds"] += 1
        for tc in result.tool_calls:
            try:
                out, ok = _result_text(execute(tc)), True
            except ToolError as exc:
                out, ok = json.dumps({"error": str(exc)}), False
            trace.append(ToolTrace(box["rounds"], tc.name, dict(tc.arguments), out, ok))
            messages.append(Message(role="tool", tool_call_id=tc.id, content=out))
