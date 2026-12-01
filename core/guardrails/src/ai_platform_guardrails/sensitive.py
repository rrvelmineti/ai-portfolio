"""``SENSITIVE_DATA_MODE``: refuse non-synthetic use unless the evidence is there (ADR 0025).

This repository is synthetic data only. Turning the mode ``on`` (real personal or health data)
fails closed at start-up unless *all* of these hold:

1. the committed independent-set result for the active spaCy model meets the documented
   thresholds (full-name recall ≥ 95 % with a partly masked name a miss, false-positive rate
   ≤ 5 %, on at least ``MIN_NAMES`` gold names and ``MIN_CLEAN`` clean documents);
2. ``SENSITIVE_DATA_BAA_SIGNED=true``: a signed BAA and paid, no-training model tiers are in
   place. No score replaces this.

A passing score is necessary, never sufficient.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

from ai_platform_guardrails.independent import FP_MAX, MIN_CLEAN, MIN_NAMES, RECALL_MIN

DEFAULT_RESULTS = Path(__file__).resolve().parents[4] / "docs" / "independent-names-results.json"


class SensitiveDataRefused(RuntimeError):
    """Real data was requested but the evidence for it is missing or below the thresholds."""


def sensitive_mode_on(environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    value = (env.get("SENSITIVE_DATA_MODE") or "off").strip().lower()
    if value not in ("on", "off"):
        raise SensitiveDataRefused("SENSITIVE_DATA_MODE must be 'on' or 'off'")
    return value == "on"


def check_sensitive_mode(
    environ: Mapping[str, str] | None = None, results_path: Path | None = None
) -> None:
    """Raise ``SensitiveDataRefused`` unless real data may be used. A no-op when the mode is off."""
    env = os.environ if environ is None else environ
    if not sensitive_mode_on(env):
        return
    model = env.get("GUARDRAILS_SPACY_MODEL") or "en_core_web_lg"
    path = results_path or Path(env.get("SENSITIVE_RESULTS_PATH") or DEFAULT_RESULTS)
    try:
        stored = json.loads(path.read_text("utf-8"))["results"][model]
    except (OSError, KeyError, ValueError):
        raise SensitiveDataRefused(
            f"SENSITIVE_DATA_MODE=on needs an independent-set result for '{model}' "
            f"({path.name} is missing it): synthetic data only."
        ) from None
    problems = []
    if stored.get("names", 0) < MIN_NAMES or stored.get("clean_documents", 0) < MIN_CLEAN:
        problems.append("the independent set was too small to count")
    if stored.get("recall", 0.0) < RECALL_MIN:
        problems.append(f"name recall {stored.get('recall', 0.0):.1%} < {RECALL_MIN:.0%}")
    if stored.get("false_positive_rate", 1.0) > FP_MAX:
        problems.append(
            f"false-positive rate {stored.get('false_positive_rate', 1.0):.1%} > {FP_MAX:.0%}"
        )
    if problems:
        raise SensitiveDataRefused(
            f"SENSITIVE_DATA_MODE=on refused for '{model}': "
            + "; ".join(problems)
            + ". Synthetic data only."
        )
    if (env.get("SENSITIVE_DATA_BAA_SIGNED") or "").strip().lower() != "true":
        raise SensitiveDataRefused(
            "SENSITIVE_DATA_MODE=on also needs a signed BAA and paid no-training model tiers "
            "(SENSITIVE_DATA_BAA_SIGNED=true): a score alone is never enough."
        )
