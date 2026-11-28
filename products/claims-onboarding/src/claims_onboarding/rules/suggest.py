"""AI-suggested rules (ADR 0015): one gateway call per file proposes extra data-quality
rules from the dictionary and **masked** field profiles.

The model sees, per mapped dictionary field: the shape of its masked values, the blank
and distinct shares, a few masked samples and, for amounts (never masked), min and max.
No original value reaches it; samples go inside ``wrap_untrusted`` and gateway guardrails
stay on. Proposals must match the engine's rule schema: an invalid one is dropped, and
one that repeats an existing rule is marked ``duplicate``. Each proposal is then run
locally on the original values, so the analyst sees how many rows it would flag before
accepting it as a draft (which still needs a second person's approval).
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, Field

from claims_onboarding.mapping.shape import column_shape
from claims_onboarding.rules.engine import Rule, RuleError, rule_key, validate
from claims_onboarding.synthetic.dictionary import Dictionary

PROMPT_VERSION = "rules-v1"
SAMPLES = 5
MAX_PROPOSALS = 20


class Proposal(BaseModel):
    field: str
    type: str = Field(description="One of the engine's rule types")
    params: dict[str, Any] = Field(default_factory=dict)
    severity: str = Field(description="blocker or warning")
    reason: str = Field(default="", description="One short sentence")


class Proposals(BaseModel):
    rules: list[Proposal]


@dataclass
class Suggested:
    rule: Rule
    reason: str
    duplicate: bool = False

    def to_json(self) -> dict[str, Any]:
        return {"field": self.rule.field, "type": self.rule.type, "params": dict(self.rule.params),
                "severity": self.rule.severity, "text": self.rule.text(), "reason": self.reason,
                "duplicate": self.duplicate, "rule_key": rule_key(self.rule)}  # fmt: skip


@dataclass
class SuggestResult:
    suggestions: list[Suggested] = field(default_factory=list)
    invalid: int = 0
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    error: str | None = None
    cache_key: str = ""

    def to_json(self) -> dict[str, Any]:
        return {"suggestions": [s.to_json() for s in self.suggestions], "invalid": self.invalid,
                "model": self.model, "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens, "latency_ms": self.latency_ms,
                "error": self.error, "cache_key": self.cache_key}  # fmt: skip


def profile(masked: Mapping[str, Sequence[str]]) -> dict[str, dict[str, Any]]:
    """Per field: shape, blank and distinct shares, masked samples, numeric range."""
    out: dict[str, dict[str, Any]] = {}
    for name, values in masked.items():
        filled = [v.strip() for v in values if v.strip()]
        n = max(len(values), 1)
        info: dict[str, Any] = {
            "shape": column_shape(filled[:200]), "blank_share": round(1 - len(filled) / n, 3),
            "distinct_share": round(len(set(filled)) / max(len(filled), 1), 3),
            "samples": list(dict.fromkeys(filled))[:SAMPLES],
        }  # fmt: skip
        numbers = []
        for v in filled:
            try:
                numbers.append(Decimal(v.replace("$", "").replace(",", "")))
            except InvalidOperation:
                continue
        if filled and len(numbers) >= 0.95 * len(filled):
            info["min"], info["max"] = str(min(numbers)), str(max(numbers))
        out[name] = info
    return out


SYSTEM = """You propose data-quality rules for a health plan's claims extract.
You get the target dictionary with the rules it already has, and a profile of each mapped
field computed from MASKED values (identifiers replaced by look-alikes, dates reduced to the
year). Propose up to {n} ADDITIONAL rules that would catch real data problems, not ones the
dictionary already has. Use only these rule types and parameters:
required; unique; number; not_negative; date {{"format": "client"}}; not_future;
not_before {{"field": f}}; not_after {{"field": f}}; not_greater_than {{"field": f}}; icd10;
one_of {{"values": [...]}}; length {{"chars": n}} or {{"digits": n}};
between {{"min": "x", "max": "y"}}.
Severity is "blocker" (the file can't go live) or "warning". Give a short reason each.

Dictionary and existing rules:
{fields}"""


def build_prompt(profiles: Mapping[str, Any], dictionary: Dictionary,
                 existing: Sequence[Rule]) -> tuple[str, str]:  # fmt: skip
    by_field: dict[str, list[str]] = {}
    for r in existing:
        by_field.setdefault(r.field, []).append(r.text())
    fields = "\n".join(f"- {f.name} ({f.type}): {f.description}. Rules: "
                       f"{'; '.join(by_field.get(f.name, [])) or 'none'}"
                       for f in dictionary.fields)  # fmt: skip
    payload = json.dumps({"fields": dict(sorted(profiles.items()))}, ensure_ascii=False)
    return SYSTEM.format(n=MAX_PROPOSALS, fields=fields), payload


def suggest(profiles: Mapping[str, Any], dictionary: Dictionary, existing: Sequence[Rule], *,
            alias: str, gateway: Any = None, cache: Any = None,  # noqa: ANN401 - Gateway, Cache
            source: str = "claims-file") -> SuggestResult:  # fmt: skip
    """One model call; never raises for model trouble (``error`` says why)."""
    from ai_platform_gateway import GatewayError, get_gateway
    from ai_platform_guardrails.injection.untrusted import wrap_untrusted

    system, payload = build_prompt(profiles, dictionary, existing)
    key = hashlib.sha256(json.dumps([PROMPT_VERSION, alias, system, payload]).encode()).hexdigest()
    raw = cache.get(key) if cache is not None else None
    result = SuggestResult(cache_key=key)
    if raw is None:
        start = time.perf_counter()
        try:
            out = (gateway or get_gateway()).complete(
                "Profiles of the mapped fields:\n" + wrap_untrusted(payload, f"file:{source}"),
                alias, system=system, response_schema=Proposals, max_tokens=4096,
                temperature=0.0, timeout_s=90, metadata={"purpose": "claims_rule_suggestions"},
            )  # fmt: skip
        except GatewayError as exc:
            result.error = f"{type(exc).__name__}: {str(exc)[:200]}"
            result.latency_ms = round((time.perf_counter() - start) * 1000, 1)
            return result
        raw = {"proposals": [p.model_dump() for p in out.parsed.rules], "model": out.model,
               "input_tokens": out.input_tokens, "output_tokens": out.output_tokens,
               "latency_ms": round(out.latency_ms, 1)}  # fmt: skip
        if cache is not None:
            cache.put(key, raw)
    result.model, result.latency_ms = raw["model"], raw["latency_ms"]
    result.input_tokens, result.output_tokens = raw["input_tokens"], raw["output_tokens"]
    have = {(rule_key(r), json.dumps(dict(r.params), sort_keys=True)) for r in existing}
    seen: set[tuple[str, str]] = set()
    for p in raw["proposals"][:MAX_PROPOSALS]:
        try:
            rule = validate(Rule(str(p["field"]), str(p["type"]), dict(p.get("params") or {}),
                                 str(p["severity"])), dictionary.names)  # fmt: skip
        except (RuleError, KeyError, TypeError, ValueError):
            result.invalid += 1
            continue
        ident = (rule_key(rule), json.dumps(dict(rule.params), sort_keys=True))
        if ident in seen:
            continue
        seen.add(ident)
        reason = " ".join(str(p.get("reason", "")).split())[:200]
        result.suggestions.append(Suggested(rule, reason, duplicate=ident in have))
    return result


__all__ = ["Proposal", "Proposals", "SuggestResult", "Suggested", "profile", "suggest"]
