"""Score the independent name set with the *current* spaCy model and merge the result into
``docs/independent-names-results.json`` (one entry per model) and its markdown.

    uv run python scripts/independent_names_report.py                              # full (lg)
    GUARDRAILS_SPACY_MODEL=en_core_web_sm uv run python scripts/independent_names_report.py
"""

from __future__ import annotations

import json
from pathlib import Path

from ai_platform_common.logging import configure_logging
from ai_platform_guardrails.independent import load_samples, render_markdown, score_names

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "docs" / "independent-names-results.json"


def main() -> int:
    configure_logging("WARNING")
    samples, manifest = load_samples(ROOT / "eval" / "independent_names")
    result = score_names(samples)
    stored = json.loads(RESULTS.read_text("utf-8")) if RESULTS.exists() else {"results": {}}
    stored["set_sha256"] = manifest["frozen_file_sha256"]
    stored["results"][result["model"]] = result
    RESULTS.write_text(json.dumps(stored, indent=2, sort_keys=True) + "\n", "utf-8")
    RESULTS.with_suffix(".md").write_text(render_markdown(stored["results"], manifest), "utf-8")
    print(json.dumps({k: result[k] for k in ("model", "names", "recall", "false_positive_rate",
                                             "meets_threshold")}))  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
