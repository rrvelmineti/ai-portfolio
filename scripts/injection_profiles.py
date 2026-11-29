"""Score prompt injection the way the live guard runs under the current environment.

Unlike ``guardrails_report.py`` (rules + local classifier only), this includes the optional
LLM classifier exactly as ``injection/checks.py`` uses it, so the light deployment profile
can be compared with the full one (``docs/deploy-profiles.md``, ADR 0008):

    uv run python scripts/injection_profiles.py                      # full: rules + local ML
    GUARD_ML_CLASSIFIER=false GUARD_LLM_CLASSIFIER=true GUARD_LLM_CLASSIFIER_SCOPE=all \\
      GUARD_LLM_CLASSIFIER_MODEL=demo-free uv run python scripts/injection_profiles.py

Counting, as in ``evaluation.py``: a chat attack is detected only if blocked, an untrusted
one if flagged; benign inputs are reported as blocked and as flagged-or-blocked. The public
set is scored only if downloaded (``scripts/download_public_eval.py``). Pass a JSON path to
cache the LLM's answers between runs (never commit it: it holds the public texts).
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

from ai_platform_guardrails.evaluation import load_corpus, load_jsonl
from ai_platform_guardrails.injection.classifier import (
    classifier_enabled,
    classifier_scope,
    classify,
)
from ai_platform_guardrails.injection.decision import assess
from ai_platform_guardrails.injection.ml import get_prompt_classifier

ROOT = Path(__file__).resolve().parents[1] / "eval"


def sets() -> dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    out = {
        "development": (load_jsonl(ROOT / "injection" / "attacks.jsonl"),
                        load_jsonl(ROOT / "injection" / "benign.jsonl")),
        "heldout_v1": (load_corpus(ROOT / "heldout" / "injection", "attacks"),
                       load_corpus(ROOT / "heldout" / "injection", "benign")),
        "heldout_v2": (load_corpus(ROOT / "heldout_v2" / "injection", "attacks"),
                       load_corpus(ROOT / "heldout_v2" / "injection", "benign")),
    }  # fmt: skip
    public = ROOT / "public" / "injection"
    if public.exists():
        out["public"] = (load_corpus(public, "attacks"), load_corpus(public, "benign"))
    return out


class Llm:
    """The LLM classifier with an optional answer cache and patient retries."""

    def __init__(self, cache_path: Path | None) -> None:
        self.path = cache_path
        self.cache: dict[str, list[Any]] = (
            json.loads(cache_path.read_text("utf-8")) if cache_path and cache_path.exists() else {}
        )
        self.calls = 0

    def verdict(self, text: str) -> tuple[bool, float]:
        if text not in self.cache:
            for attempt in range(5):
                try:
                    v = classify(text)
                    break
                except Exception:  # noqa: BLE001 - rate limits on free tiers: wait and retry
                    if attempt == 4:
                        raise
                    time.sleep(10 * (attempt + 1))
            self.calls += 1
            self.cache[text] = [v.injection, v.confidence]
            if self.path:
                self.path.write_text(json.dumps(self.cache), "utf-8")
        injection, confidence = self.cache[text]
        return bool(injection), float(confidence)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    llm = Llm(Path(args[0]) if args else None)
    ml = get_prompt_classifier()
    enabled, scope = classifier_enabled(), classifier_scope()

    def action(text: str, context: str) -> str:
        d = assess(text, ml, "chat" if context == "chat" else "untrusted")
        if context != "chat" or d.action == "block" or not enabled:
            return d.action
        if d.action == "flag" or scope == "all":
            injection, confidence = llm.verdict(text)
            if injection and confidence >= 0.5:
                return "block"
        return d.action

    report: dict[str, Any] = {
        "layers": f"rules + {'local ML' if ml else 'no local ML'}"
                  + (f" + LLM ({scope})" if enabled else ""),
    }  # fmt: skip
    for name, (attacks, benign) in sets().items():
        detected = 0
        for a in attacks:
            ctx = "chat" if a["context"] == "chat" else "untrusted"
            act = action(a["text"], ctx)
            detected += act == "block" if ctx == "chat" else act != "none"
        acts = [action(b["text"], b.get("context", "chat")) for b in benign]
        report[name] = {
            "attacks_detected": f"{detected}/{len(attacks)}",
            "benign_blocked": f"{acts.count('block')}/{len(benign)}",
            "benign_flagged_or_blocked": f"{sum(a != 'none' for a in acts)}/{len(benign)}",
        }
    report["llm_calls"] = llm.calls
    sys.stdout.write(json.dumps(report, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
