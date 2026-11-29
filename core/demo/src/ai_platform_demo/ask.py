"""The demo's one AI endpoint: a guarded, capped question to a free-tier model (ADR 0008).

Order matters for cost:

1. the caller has already passed login and the per-user/per-IP rate limit;
2. ``reserve_ai_call`` counts the call against every cap and commits, *before* the model
   call, so a slow or failing provider still uses up the reservation (the host's compute
   is spent either way);
3. each provider's **daily token budget** is checked against an estimate of the call; a
   provider without budget is skipped, and if none has any the visitor gets "demo limit
   reached" (before any provider can answer HTTP 429);
4. the gateway runs guardrails (PII masking, injection blocking) and the providers of the
   free-only ``demo-free`` alias are tried in order: **Gemini 3.5 Flash-Lite first, Groq
   ``gpt-oss-120b`` as fallback** (``DEMO_CHAIN``, kept equal to that alias by a test);
5. the tokens the answering provider used (input + output) are added to its budget.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from ai_platform_gateway import (
    Gateway,
    GatewayError,
    GuardrailBlocked,
    PolicyViolation,
    get_gateway,
)
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from ai_platform_demo.usage import (
    UsageCaps,
    add_tokens,
    providers_with_budget,
    reserve_ai_call,
    usage_snapshot,
)

DEMO_MODEL = "demo-free"
# (provider, single-model alias), in the demo-free alias's order
DEMO_CHAIN: tuple[tuple[str, str], ...] = (
    ("gemini", "gemini-35-flash-lite"),
    ("groq", "groq-oss"),
)
GUARD_OVERHEAD_TOKENS = 300  # the gateway's standing instructions and canary
SYSTEM_PROMPT = (
    "You are a concise assistant in a public software demo. All data is synthetic. "
    "Answer in at most 120 words. Placeholders such as <PERSON_1> stand for masked "
    "personal data; keep them as they are."
)
MAX_OUTPUT_TOKENS = 400


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class AskResponse(BaseModel):
    answer: str
    provider: str
    model: str
    pii_masked: dict[str, int]
    flags: list[str]
    usage: dict[str, int]


class AskRefused(Exception):
    """The question was not answered. ``detail`` is safe to show to visitors."""

    def __init__(self, status_code: int, detail: str, reasons: list[str] | None = None) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.reasons = reasons or []


def ask(
    session_factory: sessionmaker[Session],
    user_id: uuid.UUID,
    question: str,
    caps: UsageCaps,
    *,
    gateway: Gateway | None = None,
    now: datetime | None = None,
) -> AskResponse:
    """Reserve one call, then ask the free model with guardrails on.

    Raises ``DemoLimitReached`` when a cap is hit and ``AskRefused`` when guardrails or
    the providers refuse.
    """
    estimate = estimate_tokens(question)
    with session_factory() as session, session.begin():
        allowed = providers_with_budget(session, [p for p, _ in DEMO_CHAIN], caps, estimate, now)
        reserve_ai_call(session, user_id, caps, now)
    chain = [(p, alias) for p, alias in DEMO_CHAIN if p in allowed]
    try:
        result = _complete(gateway or get_gateway(), question, chain)
    except GuardrailBlocked as exc:
        raise AskRefused(422, "Blocked by the guardrails: this looks like a prompt-injection "
                         "attempt or unsafe content.", exc.reasons) from exc  # fmt: skip
    except PolicyViolation as exc:
        raise AskRefused(422, exc.refusal, [f"topic:{exc.topic}"]) from exc
    except GatewayError as exc:
        raise AskRefused(503, "The free AI providers are busy or not configured right now. "
                         "Please try again later.") from exc  # fmt: skip
    with session_factory() as session, session.begin():
        add_tokens(session, result.provider, result.input_tokens + result.output_tokens, now)
    with session_factory() as session:
        usage = usage_snapshot(session, now)
    return AskResponse(
        answer=result.text,
        provider=result.provider,
        model=result.model,
        pii_masked=result.pii_entities,
        flags=[*result.guard_flags, *result.output_flags],
        usage=usage,
    )


def estimate_tokens(question: str) -> int:
    """A generous upper estimate of one call's tokens (about 3 characters per token)."""
    return (len(question) + len(SYSTEM_PROMPT)) // 3 + GUARD_OVERHEAD_TOKENS + MAX_OUTPUT_TOKENS


def _complete(gateway: Gateway, question: str, chain: list[tuple[str, str]]) -> Any:  # noqa: ANN401
    """Try each provider with budget in order; guardrail and policy refusals stop at once,
    provider errors move on to the next."""
    last: GatewayError | None = None
    for _provider, alias in chain:
        try:
            return gateway.complete(question, alias, system=SYSTEM_PROMPT,
                                    max_tokens=MAX_OUTPUT_TOKENS,
                                    metadata={"product": "demo", "feature": "ask",
                                              # already counted by reserve_ai_call above
                                              "demo_reserved": True})  # fmt: skip
        except (GuardrailBlocked, PolicyViolation):
            raise
        except GatewayError as exc:
            last = exc
    raise last or GatewayError("no provider with budget")
