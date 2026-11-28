"""Evaluate the rules engine and AI-suggested rules on clients 1-13.

    uv run python -m claims_onboarding.rules.evaluate     # writes docs/rules-results.md

1. **Agreement:** the engine's built-in rules on all 26 files must find exactly the keyed
   errors (the Phase 2 checker's ground truth); client 1 week 1 must give the original 52
   plus the 4 derived ``paid_date`` errors.
2. **Performance:** time per 10k rows and for a 100k-row file, and peak memory.
3. **AI suggestions**, per client and per model. Every cell a suggestion flags is:
   - a **hit** if the error key has an error in that cell;
   - a **false positive** if it has none and the suggestion is a rule type the dictionary
     already applies to that field: the reference checker confirms the cell is valid
     under the dictionary's rules;
   - **unverified** otherwise: a new kind of check the keys don't cover (for example
     outlier amounts), which nobody can mark right or wrong from the keys.

   Suggestions that repeat an existing rule are counted separately and left out. Model
   answers are cached in ``data/eval/rules_llm_cache.json`` (masked data only).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import tracemalloc
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from claims_onboarding.ingestion.parse import Overrides, parse
from claims_onboarding.ingestion.safety import Limits, check
from claims_onboarding.mapping.evaluate import JsonCache, PacedGateway
from claims_onboarding.privacy.classify import classify_columns
from claims_onboarding.privacy.mask import mask_table, surrogate_key
from claims_onboarding.rules.engine import Context, builtin_rules, evaluate
from claims_onboarding.rules.suggest import (
    SUSPICIOUS_LABEL,
    SUSPICIOUS_SHARE,
    is_suspicious,
    suggest,
)
from claims_onboarding.synthetic.dictionary import (
    DATA_DIR,
    HELDOUT_DIR,
    SYNTHETIC_DIR,
    load_dictionary,
)

CACHE_PATH = DATA_DIR / "eval" / "rules_llm_cache.json"
RESULTS_JSON = Path(__file__).resolve().parents[3] / "docs" / "rules-results.json"
RESULTS_MD = RESULTS_JSON.with_suffix(".md")
EVAL_KEY = b"rules-evaluation-only-tenant-key"
BUDGET_100K_S = 10.0


@dataclass
class FileData:
    path: str
    client: int
    week: int
    ctx: Context
    originals: dict[str, list[str]]
    masked: dict[str, list[str]]
    errors: list[dict[str, Any]]


def load_files() -> list[FileData]:
    out = []
    limits = Limits()
    for root in (SYNTHETIC_DIR, HELDOUT_DIR):
        manifest = json.loads((root / "manifest.json").read_text("utf-8"))
        for e in manifest["files"]:
            data = (root / e["path"]).read_bytes()
            kind = check(e["path"].rsplit("/", 1)[1], data, limits).kind or "text"
            p = parse(data, kind, Overrides(), limits)
            mk = json.loads((root / e["mapping_key"]["path"]).read_text("utf-8"))["columns"]
            classes = classify_columns(p.headers, p.rows)
            key = surrogate_key(EVAL_KEY, uuid.uuid5(uuid.NAMESPACE_URL, e["path"]))
            masked_rows = mask_table(p.rows, classes, key, as_of_year=2026).rows
            where = {c["target"]: i for i, c in enumerate(mk) if c["target"] != "unmapped"}
            out.append(FileData(
                e["path"], e["client"], e["week"],
                Context(e["date_format"], e["amount_style"], date.fromisoformat(e["as_of"])),
                {f: [r[i] for r in p.rows] for f, i in where.items()},
                {f: [r[i] for r in masked_rows] for f, i in where.items()},
                json.loads((root / e["error_key"]["path"]).read_text("utf-8"))["errors"],
            ))  # fmt: skip
    return out


def agreement(files: Sequence[FileData]) -> dict[str, Any]:
    d = load_dictionary()
    rules = builtin_rules(d)
    disagree, keyed_total, client1 = [], 0, {}
    for f in files:
        found = {(r, o.rule.field, o.rule.text(f.ctx.date_format), o.rule.severity)
                 for o in evaluate(f.originals, rules, f.ctx, d) for r in o.rows}  # fmt: skip
        keyed = {(e["row"], e["field"], e["rule"], e["severity"]) for e in f.errors}
        keyed_total += len(keyed)
        if found != keyed:
            disagree.append({"file": f.path, "missed": len(keyed - found),
                             "extra": len(found - keyed)})  # fmt: skip
        if f.client == 1 and f.week == 1:
            legacy = sum(1 for e in f.errors if e.get("origin") == "legacy")
            client1 = {"legacy": legacy, "derived_paid_date": len(f.errors) - legacy,
                       "found": len(found)}  # fmt: skip
    return {"files": len(files), "keyed_errors": keyed_total, "disagreeing_files": disagree,
            "client1_week1": client1}  # fmt: skip


def performance(files: Sequence[FileData]) -> dict[str, Any]:
    d = load_dictionary()
    rules = builtin_rules(d)
    base = files[0]
    n = len(next(iter(base.originals.values())))
    big = {k: (v * (100_000 // n + 1))[:100_000] for k, v in base.originals.items()}
    start = time.perf_counter()
    evaluate(big, rules, base.ctx, d)
    seconds = time.perf_counter() - start
    tracemalloc.start()
    evaluate(big, rules, base.ctx, d)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return {"rules": len(rules), "rows": 100_000, "seconds": round(seconds, 3),
            "seconds_per_10k_rows": round(seconds / 10, 4), "budget_seconds": BUDGET_100K_S,
            "within_budget": seconds <= BUDGET_100K_S,
            "peak_memory_mb": round(peak / 1e6, 1)}  # fmt: skip


def suggestions(files: Sequence[FileData], aliases: Sequence[str], *, refresh: bool = False,
                gateway: Any = None) -> dict[str, Any]:  # noqa: ANN401  # fmt: skip
    from claims_onboarding.rules.suggest import profile

    d = load_dictionary()
    existing = builtin_rules(d)
    covered: dict[str, set[str]] = defaultdict(set)
    for r in existing:
        covered[r.field].add(r.type)
    cache = JsonCache(CACHE_PATH, refresh=refresh)
    gw = gateway or PacedGateway()
    report: dict[str, Any] = {}
    for alias in aliases:
        per_client: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        unverified_rules: dict[str, int] = defaultdict(int)
        tokens: list[dict[str, Any]] = []
        for f in files:
            res = suggest(profile(f.masked), d, existing, alias=alias, gateway=gw, cache=cache,
                          source=f.path)  # fmt: skip
            c = per_client[f.client]
            c["files"] += 1
            if res.error:
                c["model_errors"] += 1
                continue
            tokens.append({"file": f.path, "input_tokens": res.input_tokens,
                           "output_tokens": res.output_tokens})  # fmt: skip
            c["proposed"] += len(res.suggestions) + res.invalid + res.hidden_duplicates
            c["invalid"] += res.invalid
            c["hidden_duplicates"] += res.hidden_duplicates
            c["variants"] += sum(1 for s in res.suggestions if s.variant)
            new = [s for s in res.suggestions if not s.variant]
            c["new_rules"] += len(new)
            keyed = {(e["row"], e["field"]) for e in f.errors}
            caught: set[tuple[int, str]] = set()
            n_rows = len(next(iter(f.originals.values()), []))
            for o in evaluate(f.originals, [s.rule for s in new], f.ctx, d):
                suspicious = is_suspicious(len(o.rows), n_rows)
                c["suspicious"] += suspicious
                for row in o.rows:
                    cell = (row, o.rule.field)
                    if cell in keyed:
                        c["hits"] += 1
                        caught.add(cell)
                    elif o.rule.type in covered[o.rule.field]:
                        c["false_positives"] += 1
                    else:
                        c["unverified"] += 1
                        unverified_rules[
                            f"client {f.client}: {o.rule.field} {o.rule.text(f.ctx.date_format)}"
                            + (f" ({SUSPICIOUS_LABEL})" if suspicious else "")
                        ] += 1
            c["keyed_cells"] += len(keyed)
            c["keyed_cells_caught"] += len(caught)
        rows = {}
        for client, c in sorted(per_client.items()):
            judged = c["hits"] + c["false_positives"]
            rows[str(client)] = {**c, "precision": round(c["hits"] / judged, 4) if judged else None,
                                 "recall": round(c["keyed_cells_caught"] / c["keyed_cells"], 4)
                                 if c["keyed_cells"] else None}  # fmt: skip
        top = sorted(unverified_rules.items(), key=lambda kv: -kv[1])[:8]
        used = [t for t in tokens if t["input_tokens"] or t["output_tokens"]]
        total = sum(t["input_tokens"] + t["output_tokens"] for t in used)
        report[alias] = {
            "clients": rows,
            "top_unverified": [{"rule": k, "cells": v} for k, v in top],
            "tokens": {
                "per_file": tokens,
                "total": total,
                "mean_per_file": round(total / len(used)) if used else 0,
            },
        }
    return report


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def render(report: dict[str, Any]) -> str:
    a, p = report["agreement"], report["performance"]
    c1 = a["client1_week1"]
    out = ["# Rules results (Spec 1 Phase 6)", "",
           "Generated by `uv run python -m claims_onboarding.rules.evaluate`. Clients 1-10 "
           "(development) and 11-13 (held out), both weeks. Synthetic data.", "",
           "## Agreement with the reference checker", "",
           f"- Files: {a['files']}; keyed errors: {a['keyed_errors']}; files where the "
           f"engine's built-in rules disagree with the error key: "
           f"**{len(a['disagreeing_files'])}**.",
           f"- Client 1 week 1: {c1.get('found')} found = {c1.get('legacy')} original errors "
           f"+ {c1.get('derived_paid_date')} derived `paid_date` errors.", "",
           "## Performance", "",
           f"{p['rules']} built-in rules on a {p['rows']:,}-row file: **{p['seconds']} s** "
           f"({p['seconds_per_10k_rows']} s per 10k rows), peak memory {p['peak_memory_mb']} MB; "
           f"budget {p['budget_seconds']} s: {'met' if p['within_budget'] else 'NOT met'}.", "",
           "## AI-suggested rules", "",
           "Per client (both weeks). *Hits* = flagged cells with a keyed error; *false "
           "positives* = flagged cells the reference checker confirms valid under the "
           "dictionary's rules (same rule type on the field); *unverified* = flagged by a new "
           "kind of check the keys don't cover. Exact duplicates of existing rules are hidden "
           "(counted); variants (same check, other severity) are left out of the scores. "
           f"*Suspicious* = would flag more than {int(SUSPICIOUS_SHARE * 100)}% of the rows "
           f"(shown as \"{SUSPICIOUS_LABEL}\"). "
           "Precision = hits / (hits + false positives); recall = keyed cells caught / keyed "
           "cells.", ""]  # fmt: skip
    if report.get("pending"):
        out += [f"**Pending:** {'; '.join(report['pending'])}.", ""]
    for alias, data in report["suggestions"].items():
        rows = data["clients"]
        out += [f"### {alias}", "",
                "| Client | Proposed | Invalid | Hidden duplicates | Variants | New rules | "
                "Suspicious | Hits | False positives | Unverified | Precision | Recall | "
                "Model errors |",
                "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
        for client, c in rows.items():
            out.append(f"| {client} | {c.get('proposed', 0)} | {c.get('invalid', 0)} | "
                       f"{c.get('hidden_duplicates', 0)} | {c.get('variants', 0)} | "
                       f"{c.get('new_rules', 0)} | {c.get('suspicious', 0)} | {c.get('hits', 0)} | "
                       f"{c.get('false_positives', 0)} | {c.get('unverified', 0)} | "
                       f"{_pct(c['precision'])} | {_pct(c['recall'])} | "
                       f"{c.get('model_errors', 0)} |")  # fmt: skip
        if data["top_unverified"]:
            out += [
                "",
                "Largest *unverified* flags (a new rule the keys can't judge; an analyst "
                "must: a rule that flags almost every row is usually wrong):",
                "",
            ]
            out += [f"- {u['rule']}: {u['cells']} cells" for u in data["top_unverified"]]
        tk = data.get("tokens")
        if tk:
            out += [
                "",
                f"Tokens per file (input + output): mean **{tk['mean_per_file']:,}**, "
                f"total {tk['total']:,} over {sum(1 for t in tk['per_file'] if t['input_tokens'])} "
                "files answered.",
                "",
                "| File | Input tokens | Output tokens |",
                "|---|---|---|",
            ]
            out += [
                f"| {t['file']} | {t['input_tokens']:,} | {t['output_tokens']:,} |"
                if t["input_tokens"]
                else f"| {t['file']} | (no answer) | |"
                for t in tk["per_file"]
            ]
        out.append("")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - CLI over the above
    parser = argparse.ArgumentParser(prog="python -m claims_onboarding.rules.evaluate")
    parser.add_argument("--alias", action="append", default=None)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--pending", action="append")
    parser.add_argument(
        "--no-wait",
        action="store_true",
        help="don't wait out rate limits (e.g. a used-up daily quota)",
    )
    args = parser.parse_args(argv)
    files = load_files()
    gateway = PacedGateway(waits=()) if args.no_wait else None
    report = {"agreement": agreement(files), "performance": performance(files),
              "suggestions": suggestions(files, args.alias or ["groq-oss", "gemini-35-flash-lite"],
                                         refresh=args.refresh, gateway=gateway),
              "pending": args.pending or []}  # fmt: skip
    RESULTS_JSON.write_text(json.dumps(report, indent=1, default=str) + "\n", "utf-8")
    RESULTS_MD.write_text(render(report), "utf-8")
    sys.stdout.write(render(report))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
