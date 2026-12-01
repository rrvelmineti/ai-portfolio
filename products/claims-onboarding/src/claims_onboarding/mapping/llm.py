"""One gateway call per file: the model proposes a target for every column.

Input is only ``build_model_context`` (headers plus masked sample rows). Client headers
and samples are untrusted, so:

1. each header is screened first with the guardrails injection check (rules plus the
   local classifier); a header that looks like instructions is **withheld** from the
   prompt and its column abstains, so it can't steer the other columns;
2. the rest goes inside ``wrap_untrusted`` (the gateway adds the standing rule, a canary,
   PII masking and its own injection scan; guardrails stay on);
3. the answer must match ``MappingAnswer``: column *indices* (not header strings) and
   dictionary targets; anything else is dropped, and a target claimed twice keeps only
   its most confident column.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel, Field

from claims_onboarding.mapping.retrieval import UNMAPPED
from claims_onboarding.mapping.shape import column_shape
from claims_onboarding.synthetic.dictionary import Dictionary

PROMPT_VERSION = "mapping-v1"
DEFAULT_ALIAS = "groq-oss"
MAX_REASON = 200


class ColumnChoice(BaseModel):
    column: int = Field(ge=0, description="Index of the column in the list you were given")
    target: str = Field(description="A target field name, or 'unmapped'")
    confidence: float = Field(ge=0, le=1, description="How sure you are, 0 to 1")
    reason: str = Field(default="", description="One short sentence")  # truncated on parse


class MappingAnswer(BaseModel):
    columns: list[ColumnChoice]


@dataclass(frozen=True)
class Vote:
    target: str
    confidence: float
    reason: str


@dataclass
class LlmResult:
    votes: dict[int, Vote] = field(default_factory=dict)
    withheld: list[int] = field(default_factory=list)  # headers screened out as injection
    alias: str = ""
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    latency_ms: float = 0.0
    flags: list[str] = field(default_factory=list)
    error: str | None = None  # the call failed or was blocked: other signals still apply
    cache_key: str = ""
    cached: bool = False
    # Why no model call was made, when none was (never silent, ADR 0025): one of SKIP_REASONS.
    skipped: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "votes": {str(i): vars(v) for i, v in sorted(self.votes.items())},
            "withheld": self.withheld, "alias": self.alias, "model": self.model,
            "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
            "cost_usd": self.cost_usd, "latency_ms": self.latency_ms, "flags": self.flags,
            "error": self.error, "cache_key": self.cache_key, "skipped": self.skipped,
        }  # fmt: skip

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> LlmResult:
        votes = {int(i): Vote(**v) for i, v in data["votes"].items()}
        rest = {k: v for k, v in data.items() if k != "votes"}
        rest["skipped"] = "cache_hit"  # a stored answer was reused: no new call
        return cls(votes=votes, **rest, cached=True)


SKIP_REASONS: dict[str, str] = {
    "cap_reached": "the AI allowance is used up",
    "cache_hit": "a saved answer for the same columns was reused",
    "profile_off": "this run was asked to use the non-model signals only",
    "provider_down": "the model provider could not be reached",
    "screen_failed": "the header safety check was unavailable, so nothing was sent",
}


def model_call_note(llm: LlmResult | None, signals: Sequence[str],
                    reason: str | None = None, detail: str = "") -> dict[str, Any]:  # fmt: skip
    """One line of record for a mapping run: was the model called, and if not, why."""
    if reason is None and "llm" not in signals:
        reason = "profile_off"
    if reason is None and llm is not None and llm.skipped:
        reason, detail = llm.skipped, detail or (llm.error or "")
    if reason is not None:
        return {"called": False, "reason": reason, "meaning": SKIP_REASONS[reason],
                "detail": detail[:300]}  # fmt: skip
    return {"called": llm is not None, "reason": None, "model": llm.model if llm else "",
            "alias": llm.alias if llm else "", "detail": ""}  # fmt: skip


class Cache(Protocol):
    def get(self, key: str) -> dict[str, Any] | None: ...

    def put(self, key: str, value: dict[str, Any]) -> None: ...


SYSTEM = """You map the columns of a health plan's claims extract to a target data dictionary.
You see each column's header and a few sample values. The samples are masked: identifiers
are replaced by look-alike values, and dates keep only their year (for example ##/##/2024).
For EVERY column, choose exactly one target field from the dictionary, or "unmapped" when
the column holds something the dictionary doesn't have. Use each target field at most once.
Give an honest confidence from 0 to 1: use low values when unsure; a wrong answer with high
confidence is the worst outcome. Give a reason of one short sentence.

Target dictionary:
{fields}"""


MIN_SENTENCE_WORDS = 4


def screen_headers(headers: Sequence[str]) -> list[int]:
    """Indices of headers that look like instructions.

    A header is a label, not a sentence. The local injection classifier is noisy on short
    all-caps labels (it flagged 10 of the 223 development and held-out headers, e.g.
    ``ALLOW_AMT``), so a header is withheld when the guardrails *rules* fire, or when the
    classifier flags it **and** it reads like a sentence (four or more words).
    """
    from ai_platform_guardrails.injection.decision import assess
    from ai_platform_guardrails.injection.ml import get_prompt_classifier

    classifier = get_prompt_classifier()
    flagged = []
    for i, header in enumerate(headers):
        verdict = assess(header, classifier, "untrusted")
        sentence = len(re.findall(r"[^\W_]+", header)) >= MIN_SENTENCE_WORDS
        if verdict.rules_score > 0 or (verdict.action != "none" and sentence):
            flagged.append(i)
    return flagged


def build_prompt(context: dict[str, Any], dictionary: Dictionary,
                 withheld: Sequence[int]) -> tuple[str, str]:  # fmt: skip
    """(system, untrusted payload JSON). Withheld headers are replaced by a placeholder."""
    fields = "\n".join(f"- {f.name} ({f.type}): {f.description}" for f in dictionary.fields)
    headers: list[str] = context["headers"]
    rows: list[list[str]] = context["sample_rows"]
    columns = []
    heading_only: set[int] = set(context.get("no_sample_columns", []))  # light-profile free text
    for i, header in enumerate(headers):
        samples = [r[i] for r in rows if i < len(r)]
        if i in heading_only and i not in withheld:  # no cell value of a free-text column leaves
            columns.append({"index": i, "header": header, "samples": [],
                            "shape": "free text (values not shown)"})  # fmt: skip
        elif i in withheld:
            columns.append({"index": i, "header": "[withheld: flagged by the injection check]",
                            "samples": [], "shape": column_shape(samples)})  # fmt: skip
        else:
            columns.append({"index": i, "header": header, "samples": samples,
                            "shape": column_shape(samples)})  # fmt: skip
    return SYSTEM.format(fields=fields), json.dumps({"columns": columns}, ensure_ascii=False)


def cache_key(system: str, payload: str, alias: str) -> str:
    raw = json.dumps([PROMPT_VERSION, alias, system, payload], ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def parse_votes(answer: MappingAnswer, n_columns: int, targets: set[str],
                withheld: Sequence[int]) -> dict[int, Vote]:  # fmt: skip
    """Keep valid votes; a target claimed by several columns keeps its most confident."""
    votes: dict[int, Vote] = {}
    for c in answer.columns:
        target = c.target.strip()
        if not 0 <= c.column < n_columns or c.column in withheld or c.column in votes:
            continue
        if target not in targets and target != UNMAPPED:
            continue
        votes[c.column] = Vote(target, float(c.confidence), " ".join(c.reason.split())[:MAX_REASON])
    best: dict[str, int] = {}
    for i, v in votes.items():
        if v.target == UNMAPPED:
            continue
        if v.target not in best or v.confidence > votes[best[v.target]].confidence:
            best[v.target] = i
    return {i: v for i, v in votes.items() if v.target == UNMAPPED or best[v.target] == i}


def suggest(context: dict[str, Any], dictionary: Dictionary, *, alias: str = DEFAULT_ALIAS,
            source: str = "claims-file", gateway: Any = None,  # noqa: ANN401 - a Gateway
            cache: Cache | None = None) -> LlmResult:  # fmt: skip
    """Ask the model once for the whole file. Never raises for model trouble: the result
    carries ``error`` and the pipeline falls back to heuristics and retrieval."""
    from ai_platform_gateway import GatewayError, get_gateway
    from ai_platform_guardrails.injection.untrusted import wrap_untrusted

    headers: list[str] = context["headers"]
    try:
        withheld = screen_headers(headers)
    except Exception as exc:  # noqa: BLE001 - fail closed: no screen, no model call
        return LlmResult(
            alias=alias,
            skipped="screen_failed",
            error=f"header screen unavailable ({type(exc).__name__})",
        )
    system, payload = build_prompt(context, dictionary, withheld)
    key = cache_key(system, payload, alias)
    if cache is not None and (hit := cache.get(key)) is not None:
        return LlmResult.from_json(hit)
    result = LlmResult(withheld=withheld, alias=alias, cache_key=key)
    prompt = ("Map every column below.\n"
              + wrap_untrusted(payload, f"file:{source}"))  # fmt: skip
    start = time.perf_counter()
    try:
        out = (gateway or get_gateway()).complete(
            prompt, alias, system=system, response_schema=MappingAnswer, max_tokens=4096,
            temperature=0.0, timeout_s=90,
            # the line outside the fence is our own fixed instruction (ADR 0008, light)
            metadata={"purpose": "claims_mapping", "trusted_instructions": True},
        )  # fmt: skip
    except GatewayError as exc:
        result.error = f"{type(exc).__name__}: {str(exc)[:200]}"
        result.skipped = "provider_down"
        result.latency_ms = round((time.perf_counter() - start) * 1000, 1)
        return result  # not cached: a later run may succeed
    targets = {f.name for f in dictionary.fields}
    result.votes = parse_votes(out.parsed, len(headers), targets, withheld)
    result.model, result.flags = out.model, [*out.guard_flags, *out.output_flags]
    result.input_tokens, result.output_tokens = out.input_tokens, out.output_tokens
    result.cost_usd, result.latency_ms = out.cost_usd, round(out.latency_ms, 1)
    if cache is not None:
        cache.put(key, result.to_json())
    return result
