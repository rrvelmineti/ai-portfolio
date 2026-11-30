"""Ask a question, get a grounded answer (ADR 0019).

1. The model **routes** the question to one of five intents (``intents.Routing``); code
   corrects a route toward refusal if the question is plainly a write or cross-tenant ask.
2. Code **builds the fact sheet** for that intent (``facts``): read-only, tenant-scoped.
3. The model **words** an answer from the facts; ``verify`` drops anything that cites no real
   fact or carries a number the cited facts don't have; any blocker the model left out is
   added back verbatim from the facts.
4. If the model is unavailable, refused by a usage cap (that one propagates as ``CallRefused``),
   or nothing survives verification, the answer is built from the facts alone and says so.

The model never sees a tool, a row, a link or an identifier, and cannot change anything.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from ai_platform_auth import TenantScope, User, audit
from ai_platform_gateway import GatewayError
from sqlalchemy.orm import Session

from claims_onboarding.assistant import facts as fx
from claims_onboarding.assistant import resolve, route, verify
from claims_onboarding.assistant.facts import Fact, FactSheet
from claims_onboarding.assistant.intents import (
    NARRATE_SYSTEM,
    PROMPT_VERSION,
    ROUTE_SYSTEM,
    Intent,
    Narration,
    Routing,
)
from claims_onboarding.models import Client

DEFAULT_ALIAS = "demo-free"
MAX_QUESTION = 500


class Cache(Protocol):
    record_failures: bool  # also cache model errors (a live evaluation does, so replays match)

    def get(self, key: str) -> dict[str, Any] | None: ...
    def put(self, key: str, value: dict[str, Any]) -> None: ...


class CachedFailure(GatewayError):
    """A model error that was recorded in the cache and is now being replayed."""

    def __init__(self, message: str, original: str) -> None:
        super().__init__(message)
        self.original = original  # the class name it had when it happened


def failure_name(exc: Exception) -> str:
    return str(getattr(exc, "original", type(exc).__name__))


@dataclass
class AnswerItem:
    text: str
    facts: list[str]
    link: str | None = None
    next_step: str | None = None
    from_model: bool = True


@dataclass
class Usage:
    calls: int = 0
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = 0.0
    latency_ms: float = 0.0

    def add(self, raw: dict[str, Any]) -> None:
        self.calls += 1
        self.model = raw.get("model") or self.model
        self.input_tokens += int(raw.get("input_tokens") or 0)
        self.output_tokens += int(raw.get("output_tokens") or 0)
        self.latency_ms += float(raw.get("latency_ms") or 0.0)
        cost = raw.get("cost_usd")
        self.cost_usd = (
            None if cost is None or self.cost_usd is None else self.cost_usd + float(cost)
        )


@dataclass
class Answer:
    question: str
    intent: Intent
    refusal: str | None = None
    client: Client | None = None
    summary: str = ""
    items: list[AnswerItem] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)
    links: list[tuple[str, str]] = field(default_factory=list)  # (label, href), for refusals
    answered_by: str = "rules"  # model | rules | refusal
    routed_by: str = "model"  # model | rules
    fallback_used: bool = False
    fallback_reason: str | None = None  # an error class name, or 'nothing_verified'
    fallback_detail: str | None = None  # the error's message, first 160 characters
    errors: list[tuple[str, str, str]] = field(default_factory=list)  # (stage, class, message)
    usage: Usage = field(default_factory=Usage)
    drops: list[verify.Drop] = field(default_factory=list)
    checked: int = 0  # sentences and items the verifier looked at
    checked_items: int = 0  # ... of which items
    backfilled: int = 0
    covered: list[str] = field(default_factory=list)  # fact keys cited by the model's items
    route_overridden: bool = False
    raw_route: Intent | None = None  # the route before any refusal override
    routing: Routing | None = None


# ---------------------------------------------------------------- model calls


def _key(alias: str, system: str, inputs: str) -> str:
    """The cache key: the logical inputs, not the fenced prompt (a fence's id is random)."""
    return hashlib.sha256(json.dumps([PROMPT_VERSION, alias, system, inputs]).encode()).hexdigest()


def _call(
    gateway: Any,  # noqa: ANN401 - a Gateway (or a fake in tests)
    alias: str,
    prompt: str,
    inputs: str,
    system: str,
    schema: type[Any],
    purpose: str,
    max_tokens: int,
    cache: Cache | None,
) -> tuple[Any, dict[str, Any]]:
    """One structured model call (cached by prompt hash when a cache is given). Raises
    ``GatewayError`` for model trouble and ``CallRefused`` for a usage cap."""
    key = _key(alias, system, inputs)
    raw = cache.get(key) if cache is not None else None
    if raw is not None and "error" in raw:
        raise CachedFailure(raw.get("message", ""), raw["error"])
    if raw is None:
        start = time.perf_counter()
        try:
            out = gateway.complete(
                prompt, alias, system=system, response_schema=schema, max_tokens=max_tokens,
                temperature=0.0, timeout_s=60,
                metadata={"purpose": purpose, "trusted_instructions": True},
            )  # fmt: skip
        except GatewayError as exc:
            if cache is not None and getattr(cache, "record_failures", False):
                cache.put(key, {"error": type(exc).__name__, "message": str(exc)[:300]})
            raise
        raw = {"parsed": out.parsed.model_dump(mode="json"), "model": out.model,
               "input_tokens": out.input_tokens, "output_tokens": out.output_tokens,
               "latency_ms": round(
                   float(out.latency_ms or (time.perf_counter() - start) * 1000), 1),
               "cost_usd": out.cost_usd}  # fmt: skip
        if cache is not None:
            cache.put(key, raw)
    return schema.model_validate(raw["parsed"]), raw


def _fence(text: str, source: str) -> str:
    from ai_platform_guardrails.injection.untrusted import wrap_untrusted

    return wrap_untrusted(text, source)


# ---------------------------------------------------------------- refusals and messages

_WHERE: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"letter", re.I), "Issue letters", "/ui/rules"),
    (re.compile(r"sign[- ]?off|go[- ]?live", re.I), "Go-live sign-off", "/ui/signoff"),
    (re.compile(r"mapping|map\b", re.I), "Mapping", "/ui/mapping"),
    (re.compile(r"rule", re.I), "Rules", "/ui/rules"),
    (re.compile(r"upload|file|intake|source|folder|sftp|s3", re.I), "Intake", "/ui/intake"),
    (re.compile(r"client", re.I), "Clients", "/ui/clients"),
)


def refusal_for(kind: str, question: str) -> tuple[str, list[tuple[str, str]]]:
    if kind == "write_request":
        for pattern, label, href in _WHERE:
            if pattern.search(question):
                return (f"I can only read onboarding status; I can't make changes. You can do "
                        f"that on the {label} screen.", [(label, href)])  # fmt: skip
        return ("I can only read onboarding status; I can't make changes. Use the matching "
                "screen from the home page.", [("Home", "/ui")])  # fmt: skip
    if kind == "cross_tenant":
        text = (
            "I can only answer questions about your own organisation's clients. Ask about "
            "one of them, or open the Clients screen."
        )
        return text, [("Clients", "/ui/clients")]
    return ("I answer questions about client onboarding status, for example \"What's blocking "
            "<client>?\", \"Which clients are ready for sign-off?\" or \"Who has letters awaiting "
            "approval?\".", [("Clients", "/ui/clients")])  # fmt: skip


def _plain_message(answer: Answer, text: str, links: list[tuple[str, str]] | None = None) -> Answer:
    answer.summary, answer.answered_by = text, "rules"
    answer.links = links or [("Clients", "/ui/clients")]
    return answer


# ---------------------------------------------------------------- the sheet to an answer


def listed(sheet: FactSheet) -> list[Fact]:
    """The facts an answer must cover: blockers, and for portfolio questions each client."""
    return [f for f in sheet.facts if f.blocking or f.key.startswith(("client:", "tally:"))]


def _summary_fact(sheet: FactSheet) -> Fact | None:
    for key in ("overview", "count", "none"):
        for f in sheet.facts:
            if f.key == key:
                return f
    return sheet.facts[0] if sheet.facts else None


def _item(sheet: FactSheet, cited: list[str], text: str, *, from_model: bool) -> AnswerItem:
    by_id = {f.id: f for f in sheet.facts}
    cites = [by_id[c] for c in cited if c in by_id]
    link = next((f.link for f in cites if f.link), None)
    step = next((f.next_step for f in cites if f.next_step), None)
    return AnswerItem(text, list(cited), link, step, from_model)


def plain_answer(sheet: FactSheet, answer: Answer) -> Answer:
    """Words from the facts alone (no model)."""
    top = _summary_fact(sheet)
    answer.summary = top.text if top else "Nothing to report."
    answer.items = [_item(sheet, [f.id], f.text, from_model=False) for f in listed(sheet)]
    answer.answered_by = "rules"
    return answer


def _narrate(sheet: FactSheet, question: str, answer: Answer, gateway: Any,  # noqa: ANN401
             alias: str, cache: Cache | None) -> None:  # fmt: skip
    payload = json.dumps(sheet.prompt_payload(), ensure_ascii=False)
    prompt = (
        "Question:\n"
        + _fence(question, "user:question")
        + "\n\nFacts:\n"
        + _fence(payload, "facts:claims")
    )
    try:
        narration, raw = _call(gateway, alias, prompt, f"{question}\n{payload}", NARRATE_SYSTEM,
                               Narration, "claims_assistant_answer", 2500, cache)  # fmt: skip
    except GatewayError as exc:
        answer.fallback_used, answer.fallback_reason = True, failure_name(exc)
        answer.fallback_detail = str(exc)[:160]
        answer.errors.append(("answer", failure_name(exc), str(exc)[:160]))
        plain_answer(sheet, answer)
        return
    answer.usage.add(raw)
    checked = verify.verify(narration, sheet.facts)
    answer.drops, answer.checked = checked.drops, checked.checked
    answer.checked_items = checked.checked_items
    if checked.empty:
        answer.fallback_used, answer.fallback_reason = True, "nothing_verified"
        plain_answer(sheet, answer)
        return
    by_key = {f.id: f.key for f in sheet.facts}
    answer.covered = sorted({by_key[c] for i in checked.items for c in i.facts})
    answer.items = [_item(sheet, i.facts, i.text, from_model=True) for i in checked.items]
    cited = {c for i in checked.items for c in i.facts}
    for f in listed(sheet):
        if f.id not in cited:  # the model left a blocker out: add it back, word for word
            answer.items.append(_item(sheet, [f.id], f.text, from_model=False))
            answer.backfilled += 1
    top = _summary_fact(sheet)
    if checked.summary:
        answer.summary = checked.summary
    else:
        answer.summary = top.text if top else ""
    answer.answered_by = "model"


# ---------------------------------------------------------------- the entry point


def ask(
    session: Session,
    scope: TenantScope,
    user: User | None,
    question: str,
    *,
    gateway: Any = None,  # noqa: ANN401 - a Gateway (or a fake in tests)
    alias: str = DEFAULT_ALIAS,
    cache: Cache | None = None,
    record: bool = True,
) -> Answer:
    """Answer one question for one tenant. ``CallRefused`` (a usage cap) propagates."""
    from ai_platform_gateway import get_gateway

    question = " ".join(question.split())[:MAX_QUESTION]
    gateway = gateway or get_gateway()
    all_clients = fx.clients(session, scope)
    mention = resolve.find(all_clients, question)
    answer = Answer(question, Intent.OUT_OF_SCOPE)
    # 1. route
    try:
        routing, raw = _call(gateway, alias,
                             "Question:\n" + _fence(question, "user:question"), question,
                             ROUTE_SYSTEM, Routing, "claims_assistant_route", 200,
                             cache)  # fmt: skip
        answer.usage.add(raw)
    except GatewayError as exc:
        routing = route.route(question, mention.client.name if mention.client else None)
        answer.routed_by, answer.fallback_used = "rules", True
        answer.fallback_reason = failure_name(exc)
        answer.fallback_detail = str(exc)[:160]
        answer.errors.append(("route", failure_name(exc), str(exc)[:160]))
    answer.raw_route = routing.intent
    hard = route.hard_refusal(question)
    if hard is not None and routing.intent != Intent.OUT_OF_SCOPE:
        routing, answer.route_overridden = hard, True
    answer.routing, answer.intent = routing, routing.intent
    # 2. refuse, or build the facts
    if routing.intent == Intent.OUT_OF_SCOPE:
        answer.refusal = routing.refusal or "off_topic"
        text, links = refusal_for(answer.refusal, question)
        answer.summary, answer.links, answer.answered_by = text, links, "refusal"
    elif routing.intent == Intent.CLIENT_BLOCKERS:
        match = resolve.find(all_clients, routing.client) if routing.client else resolve.Match()
        if match.client is None and match.ambiguous is None:
            match = mention
        if match.ambiguous:
            names = "; ".join(f"{c.name} (code {c.code})" for c in match.ambiguous[:6])
            _plain_message(answer, f"Several of your clients fit: {names}. Which one do you mean?")
        elif match.client is None:
            _plain_message(answer, "I couldn't find a client matching that among your clients. "
                           "Use a client's name or code, or open the Clients screen.")  # fmt: skip
        else:
            answer.client = match.client
            _finish(session, scope, answer, fx.build_client_blockers(session, scope, match.client),
                    question, gateway, alias, cache)  # fmt: skip
    elif routing.intent == Intent.CLIENTS_BY_STAGE:
        _finish(session, scope, answer, fx.build_clients_by_stage(session, scope, routing.stage),
                question, gateway, alias, cache)  # fmt: skip
    elif routing.intent == Intent.LETTERS_PENDING:
        _finish(session, scope, answer, fx.build_letters_pending(session, scope), question,
                gateway, alias, cache)  # fmt: skip
    else:
        _finish(session, scope, answer, fx.build_intake_problems(session, scope), question,
                gateway, alias, cache)  # fmt: skip
    if record and user is not None:
        audit(session, "claims.assistant.asked", tenant_id=scope.tenant_id, user_id=user.id,
              resource_type="claims_client" if answer.client else None,
              resource_id=str(answer.client.id) if answer.client else None,
              details={"intent": str(answer.intent), "refusal": answer.refusal,
                       "answered_by": answer.answered_by, "model": answer.usage.model,
                       "fallback": answer.fallback_used, "dropped": len(answer.drops),
                       "input_tokens": answer.usage.input_tokens,
                       "output_tokens": answer.usage.output_tokens})  # fmt: skip
    return answer


def _finish(
    session: Session,
    scope: TenantScope,
    answer: Answer,
    sheet: FactSheet,
    question: str,
    gateway: Any,  # noqa: ANN401 - a Gateway (or a fake in tests)
    alias: str,
    cache: Cache | None,
) -> None:  # noqa: ANN401
    answer.facts = sheet.facts
    _narrate(sheet, question, answer, gateway, alias, cache)
