"""Column classification precision/recall and masking speed over the synthetic files.

    uv run python -m claims_onboarding.privacy.evaluate

Truth comes from each file's PII key (``weekN.pii.json``). A column counts as PII when its
key type isn't ``NONE``; precision and recall are over "is PII" (what decides masking),
and ``type_accuracy`` is the share of true PII columns given exactly the key's type.

Caveat: the header hints were written knowing the synthetic headers, so these numbers are
in-sample. Real client files will score lower; corrections (saved per client) cover the
gap.
"""

from __future__ import annotations

import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

from claims_onboarding.ingestion.parse import Overrides, parse
from claims_onboarding.ingestion.safety import Limits, check
from claims_onboarding.privacy.classify import classify_columns
from claims_onboarding.privacy.mask import mask_table
from claims_onboarding.synthetic.dictionary import SYNTHETIC_DIR

EVAL_KEY = b"evaluation-only-surrogate-key-000"


def _ratio(a: int, b: int) -> float:
    return round(a / b, 4) if b else 1.0


def evaluate(synthetic_dir: Path = SYNTHETIC_DIR, *, hide_headers: bool = False) -> dict[str, Any]:
    """``hide_headers``: classify from values alone (headers replaced by ``column N``), a
    lower bound that doesn't depend on the header hints."""
    manifest = json.loads((synthetic_dir / "manifest.json").read_text("utf-8"))
    limits = Limits()
    tp = fp = fn = exact = 0
    unmasked_pii: list[dict[str, str]] = []
    default_masked: list[dict[str, str]] = []
    per_type: dict[str, Counter[str]] = {}
    mistakes: list[dict[str, str]] = []
    rows = 0
    seconds = 0.0
    for entry in manifest["files"]:
        data = (synthetic_dir / entry["path"]).read_bytes()
        kind = check(entry["path"].rsplit("/", 1)[1], data, limits).kind or "text"
        parsed = parse(data, kind, Overrides(), limits)
        truth = {c["header"]: c["pii_type"] for c in json.loads(
            (synthetic_dir / entry["pii_key"]["path"]).read_text("utf-8"))["columns"]}  # fmt: skip
        headers = ([f"column {i}" for i in range(len(parsed.headers))] if hide_headers
                   else parsed.headers)  # fmt: skip
        classes = classify_columns(headers, parsed.rows)
        for cls, header in zip(classes, parsed.headers, strict=True):
            expected = truth[header]
            counts = per_type.setdefault(expected, Counter())
            counts["columns"] += 1
            is_pii, predicted_pii = expected != "NONE", cls.type != "NONE"
            tp += is_pii and predicted_pii
            fp += predicted_pii and not is_pii
            fn += is_pii and not predicted_pii
            if is_pii and not cls.masked:
                unmasked_pii.append({"file": entry["path"], "header": header, "type": expected})
            if not is_pii and cls.type == "UNCLASSIFIED":
                default_masked.append({"file": entry["path"], "header": header})
            if is_pii and cls.type == expected:
                exact += 1
            if cls.type == expected:
                counts["exact"] += 1
            else:
                mistakes.append({"file": entry["path"], "header": header,
                                 "expected": expected, "got": cls.type})  # fmt: skip
        start = time.perf_counter()
        mask_table(parsed.rows, classes, EVAL_KEY, as_of_year=2026)
        seconds += time.perf_counter() - start
        rows += len(parsed.rows)
    return {
        "files": len(manifest["files"]),
        "pii_columns": tp + fn,
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "precision": _ratio(tp, tp + fp),
        "recall": _ratio(tp, tp + fn),
        "type_accuracy": _ratio(exact, tp + fn),
        "pii_columns_unmasked": len(unmasked_pii),
        "unmasked_pii": unmasked_pii,
        "non_pii_columns": sum(c["columns"] for t, c in per_type.items() if t == "NONE"),
        "non_pii_masked_by_default": len(default_masked),
        "default_masked": default_masked,
        "per_type": {
            t: {"columns": c["columns"], "exact": _ratio(c["exact"], c["columns"])}
            for t, c in sorted(per_type.items())
        },  # fmt: skip
        "mistakes": mistakes,
        "rows": rows,
        "masking_ms_per_1000_rows": round(seconds * 1000 * 1000 / max(rows, 1), 1),
        "in_sample": True,
        "headers_hidden": hide_headers,
    }


def main() -> None:  # pragma: no cover - a thin CLI over evaluate()
    result = evaluate()
    blind = evaluate(hide_headers=True)
    result["headers_hidden_baseline"] = {k: blind[k] for k in (
        "precision", "recall", "true_positives", "false_positives", "false_negatives")}  # fmt: skip
    sys.stdout.write(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":  # pragma: no cover
    main()
