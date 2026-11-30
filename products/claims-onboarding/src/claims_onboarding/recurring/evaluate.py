"""Evaluate recurring-feed handling (ADR 0020; ``docs/recurring-results.md``).

    uv run python -m claims_onboarding.recurring.evaluate [--write]

Needs ``TEST_DATABASE_URL`` (a throwaway database is created and dropped). No model is called.
Judged on synthetic files only: the ten clients' raw week 2 (each with a renamed and a new column
and planted row errors, with a baseline of one file) and the eight frozen files in
``data/recurring`` (each against a baseline of two accepted files).

Measured (targets in brackets):
- every planted change detected [100%]: 20 week-2 changes (a rename and a new column per client)
  and 4 in the frozen files (a rename, a new column, a date-format change, a row spike);
- no planted file auto-accepted [0 false auto-accepts];
- clean files auto-accepted [all of them], with the share of columns needing re-review [under 10%];
- the near-limit file (rows x1.8, nothing else) auto-accepted;
- time in the checks per file, and how many columns a model would be sent.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import tempfile
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ai_platform_auth import TenantScope, User
from sqlalchemy.orm import Session

from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.recurring.evalworld import World
from claims_onboarding.synthetic.dictionary import DOCS_DIR
from claims_onboarding.synthetic.profiles import CLIENTS
from claims_onboarding.synthetic.recurring import SCENARIOS, Scenario

RESULTS_MD = DOCS_DIR / "recurring-results.md"
RESULTS_JSON = DOCS_DIR / "recurring-results.json"
EVAL_TENANT = "eval"  # the tenant the evaluation enables auto-accept for
FROZEN_CLIENTS = ("CVH", "HHP", "BWB")


def headers_sent(prompts: Sequence[str]) -> list[str]:
    """The column headings a recorded mapping prompt would have shown a model."""
    return [h for p in prompts for h in re.findall(r'"header": "([^"]*)"', p)]


def _p95(values: Sequence[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)] if ordered else 0.0


def _find(cols: list[dict[str, Any]], kind: str, **want: Any) -> bool:  # noqa: ANN401
    return any(c["kind"] == kind and all(c.get(k) == v for k, v in want.items()) for c in cols)


def week2_raw(world: World) -> list[dict[str, Any]]:
    """Each client's raw week 2 as its first recurring file, in a savepoint per client."""
    rows = []
    for profile in CLIENTS:
        with world.s.begin_nested() as sp:
            client, _ = world.onboard(profile)
            start = len(world.timed.ms)
            before = len(world.gateway.prompts)
            file = world.week2(profile, client, corrected=False)
            from claims_onboarding.recurring import service as rs

            check = rs.get_check(world.s, world.scope, file.id)
            if check is None:
                raise RuntimeError(f"{profile.code}: week 2 was not treated as recurring")
            cols = check.schema_diff.get("columns", [])
            old, new = profile.week2_rename
            sent = headers_sent(world.gateway.prompts[before:])
            rows.append({
                "client": profile.code, "outcome": str(check.outcome), "status": str(file.status),
                "reasons": sorted({str(r["kind"]) for r in check.reasons}),
                "rename_detected": _find(cols, "renamed", old_header=old, header=new),
                "added_detected": _find(cols, "added", header=profile.week2_new_column[0]),
                "columns": check.schema_diff.get("total", 0), "changed": check.changed,
                "carried": check.carried, "model_columns": sent,
                "check_ms": round(sum(world.timed.ms[start:]), 1),
            })  # fmt: skip
            sp.rollback()
    return rows


def frozen(world: World) -> list[dict[str, Any]]:
    """Baseline (corrected week 1, then corrected week 2 accepted by a manager) for three
    clients, then each frozen file in isolation."""
    clients = {}
    for code in FROZEN_CLIENTS:
        profile = next(c for c in CLIENTS if c.code == code)
        client, _ = world.onboard(profile)
        world.week2(profile, client, corrected=True)
        clients[code] = client
    out = []
    for s in SCENARIOS:
        r = world.run_scenario(s, clients[s.code])
        key = json.loads(
            (Path(world_key_path(s))).read_text("utf-8")
        )  # the answer key written with the file
        out.append(judge(s, key, r))
    return out


def world_key_path(s: Scenario) -> Path:
    from claims_onboarding.synthetic.recurring import RECURRING_DIR

    return RECURRING_DIR / s.client.slug / f"week{s.week}.recurring.json"


def judge(s: Scenario, key: dict[str, Any], r: dict[str, Any]) -> dict[str, Any]:
    cols = r["schema_columns"]
    flags = {f["kind"]: f for f in r["drift_flags"]}
    detected = []
    for change in key["planted_changes"]:
        kind = change["kind"]
        if kind == "renamed":
            ok = _find(cols, "renamed", old_header=change["from"], header=change["to"])
        elif kind == "added":
            ok = _find(cols, "added", header=change["header"])
        elif kind == "format_changed":
            ok = _find(cols, "format_changed", target_field=change["field"])
        else:
            ok = "drift_rows" in flags and flags["drift_rows"]["detail"]["ratio"] >= 2.0
        detected.append({"kind": kind, "detected": ok})
    expected_ok = r["outcome"] == key["expected_outcome"] and (
        set(key["expected_reasons"]) <= set(r["reasons"])
        if key["expected_outcome"] == "exception"
        else r["reasons"] == []
    )
    return {
        "scenario": s.id, "client": s.code, "week": s.week, "kind": s.kind,
        "expected": key["expected_outcome"], "outcome": r["outcome"], "status": r["status"],
        "expected_reasons": key["expected_reasons"], "reasons": sorted(set(r["reasons"])),
        "as_expected": expected_ok, "planted": detected, "rows": r["rows"],
        "row_ratio": key["row_ratio"], "columns": r["columns"], "changed": r["changed"],
        "carried": r["carried"], "model_columns": headers_sent(r["model_prompts"]),
        "check_ms": r["check_ms"],
    }  # fmt: skip


def summarise(week2: list[dict[str, Any]], files: list[dict[str, Any]]) -> dict[str, Any]:
    planted_w2 = len(week2) * 2
    detected_w2 = sum(w["rename_detected"] + w["added_detected"] for w in week2)
    planted_fz = sum(len(f["planted"]) for f in files)
    detected_fz = sum(c["detected"] for f in files for c in f["planted"])
    clean = [f for f in files if f["kind"] == "clean"]
    near = [f for f in files if f["kind"] == "near_limit"]
    planted_files = [f for f in files if f["planted"]]
    every = [*week2, *files]
    ms = [x["check_ms"] for x in every]
    review = [(f["changed"] / f["columns"]) if f["columns"] else 0.0 for f in clean]
    return {
        "week2_files": len(week2),
        "week2_auto_accepted": sum(w["outcome"] == "auto_accepted" for w in week2),
        "frozen_files": len(files),
        "frozen_auto_accepted": sum(f["outcome"] == "auto_accepted" for f in files),
        "frozen_expected_auto_accepted": sum(f["expected"] == "auto_accepted" for f in files),
        "planted_changes": planted_w2 + planted_fz,
        "planted_detected": detected_w2 + detected_fz,
        "week2_planted": planted_w2, "week2_detected": detected_w2,
        "frozen_planted": planted_fz, "frozen_detected": detected_fz,
        "clean_files": len(clean),
        "clean_auto_accepted": sum(f["outcome"] == "auto_accepted" for f in clean),
        "clean_review_share_max": round(max(review, default=0.0), 3),
        "clean_review_share_mean": round(sum(review) / len(review), 3) if review else 0.0,
        "near_limit_files": len(near),
        "near_limit_auto_accepted": sum(f["outcome"] == "auto_accepted" for f in near),
        "near_limit_ratio": near[0]["row_ratio"] if near else None,
        "false_auto_accepts": (sum(w["outcome"] == "auto_accepted" for w in week2)
                               + sum(f["outcome"] == "auto_accepted" for f in planted_files)),
        "planted_files": len(week2) + len(planted_files),
        "false_exceptions": sum(f["outcome"] != "auto_accepted" for f in clean + near),
        "as_expected": sum(f["as_expected"] for f in files),
        "week2_review_share_mean": round(
            sum(w["changed"] / w["columns"] for w in week2) / max(len(week2), 1), 3),
        "check_ms_mean": round(sum(ms) / max(len(ms), 1), 1),
        "check_ms_p95": round(_p95(ms), 1),
        "check_ms_frozen_mean": round(sum(f["check_ms"] for f in files) / max(len(files), 1), 1),
        "check_ms_frozen_clean_mean": round(
            sum(f["check_ms"] for f in clean + near) / max(len(clean + near), 1), 1),
        "files_timed": len(ms),
        "columns_seen": sum(x["columns"] for x in every),
        "columns_sent_to_a_model": sum(len(x["model_columns"]) for x in every),
        "files_that_would_call_a_model": sum(bool(x["model_columns"]) for x in every),
        "clean_files_that_would_call_a_model": sum(bool(f["model_columns"]) for f in clean + near),
    }  # fmt: skip


def evaluate(
    session: Session,
    scope: TenantScope,
    ing: Ingestion,
    analyst: User,
    manager: User,
) -> dict[str, Any]:
    world = World(session, scope, ing, analyst, manager)
    try:
        week2 = week2_raw(world)
        files = frozen(world)
    finally:
        world.close()
    return {"summary": summarise(week2, files), "week2": week2, "frozen": files}


def pct(n: int, d: int) -> str:
    return f"{100 * n / d:.0f}% ({n}/{d})" if d else "n/a"


def render(r: dict[str, Any]) -> str:
    s, w2, fz = r["summary"], r["week2"], r["frozen"]
    out = [
        "# Recurring feeds: results (Phase 8)",
        "",
        "Synthetic data only; no model is called. Design and its limits: "
        "[ADR 0020](../../../docs/decisions/0020-claims-recurring-feeds.md). The frozen files and "
        "their answer keys are in `data/recurring/`; regenerate this page with "
        "`uv run python -m claims_onboarding.recurring.evaluate --write`.",
        "",
        "## What was run",
        "",
        "- **Week 2 of all ten clients, as supplied** (each has one renamed and one new column and "
        "planted row errors). The first recurring file of each client, against a baseline of one "
        "file, so none can be auto-accepted: this measures **detection**, not the auto-accept "
        "rate.",
        "- **Eight frozen files** for three clients (CVH, HHP, BWB) on the week-2 schema, "
        "each judged alone against a baseline of two accepted files (the client's corrected week 1 "
        "and corrected week 2, the latter reviewed by an analyst and accepted by a manager). Three "
        "are clean, one is near the row limit (x1.8, nothing else), four have one planted "
        "change each.",
        "",
        "## Results",
        "",
        "| Measure | Result | Target |",
        "|---|---|---|",
        f"| Planted changes detected | **{pct(s['planted_detected'], s['planted_changes'])}** "
        f"(week 2: {s['week2_detected']}/{s['week2_planted']}; frozen: "
        f"{s['frozen_detected']}/{s['frozen_planted']}) | 100% |",
        f"| Planted files auto-accepted (false auto-accepts) | **{s['false_auto_accepts']}** of "
        f"{s['planted_files']} | 0 |",
        f"| Clean files auto-accepted | **{pct(s['clean_auto_accepted'], s['clean_files'])}** | "
        "all |",
        f"| Columns needing re-review on clean files | "
        f"**{s['clean_review_share_max'] * 100:.0f}%** "
        f"(max over {s['clean_files']} files) | under 10% |",
        f"| Near-limit file (rows x{s['near_limit_ratio']}, nothing else) | "
        f"{'auto-accepted' if s['near_limit_auto_accepted'] else '**not** auto-accepted'} "
        "| auto-accepted |",
        f"| Frozen files with the expected outcome and reasons | "
        f"{pct(s['as_expected'], s['frozen_files'])} | all |",
        f"| Week-2 files auto-accepted | {s['week2_auto_accepted']}/{s['week2_files']} | 0 "
        "(each has changes, errors and a one-file baseline) |",
        f"| Columns needing re-review on a week-2 file | mean "
        f"{s['week2_review_share_mean'] * 100:.0f}% (a rename and a new column) | n/a |",
        f"| Time in the checks per file | frozen files mean {s['check_ms_frozen_mean']} ms "
        f"(clean files {s['check_ms_frozen_clean_mean']} ms: diff, carry, rules, profile, drift, "
        f"decision); all {s['files_timed']} files mean {s['check_ms_mean']} ms, p95 "
        f"{s['check_ms_p95']} ms (the largest clients' week 2 take longest) | n/a |",
        f"| Columns a model would be sent | {s['columns_sent_to_a_model']} of "
        f"{s['columns_seen']} columns seen; clean files calling a model: "
        f"{s['clean_files_that_would_call_a_model']} | 0 on clean files |",
        "",
        "Human work per file: an auto-accepted file needs **no** decision. A file with changes "
        "needs a review of its changed columns (typically one or two), then a manager's accept.",
        "",
        "## Frozen files",
        "",
        "| Scenario | Planted | Expected | Got | Reasons | Changed/columns | Sent to a model |",
        "|---|---|---|---|---|---|---|",
    ]
    for f in fz:
        planted = (
            ", ".join(c["kind"] + ("" if c["detected"] else " (MISSED)") for c in f["planted"])
            or "-"
        )
        out.append(
            f"| {f['scenario']} | {planted} | {f['expected']} | "
            f"{f['outcome']}{'' if f['as_expected'] else ' (UNEXPECTED)'} | "
            f"{', '.join(f['reasons']) or '-'} | {f['changed']}/{f['columns']} | "
            f"{', '.join(f['model_columns']) or '-'} |"
        )
    out += [
        "",
        "## Week 2, as supplied",
        "",
        "| Client | Outcome | Rename found | New column found | Changed/columns | "
        "Sent to a model |",
        "|---|---|---|---|---|---|",
    ]
    for w in w2:
        out.append(
            f"| {w['client']} | {w['outcome']} | {'yes' if w['rename_detected'] else 'NO'} | "
            f"{'yes' if w['added_detected'] else 'NO'} | {w['changed']}/{w['columns']} | "
            f"{', '.join(w['model_columns']) or '-'} |"
        )
    out += [
        "",
        "## Limits",
        "",
        "- **Synthetic, and written by the same hand as the detector.** The changes were "
        "planted by the person who wrote the checks, so 100% detection shows the checks do "
        "what they were designed to do, not that they find changes nobody thought of.",
        "- **Small.** Three clean files and one near-limit file: the clean rate has a wide "
        "uncertainty (3 of 3 is compatible with a true rate well below 100%).",
        "- **Shapes can't see everything.** A day/month swap inside the same separators, and "
        "a column that keeps its heading and its shape but changes *meaning*, are not schema "
        "changes; only the data-drift checks can notice the second, and only if the counts "
        "move.",
        "- **Week-2 files can't be auto-accepted by design** (changes, planted errors and a "
        "one-file baseline), so there is no auto-accept rate for week 2.",
        "",
    ]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--write", action="store_true", help="write the results page and JSON")
    args = parser.parse_args(argv)
    from ai_platform_auth import Role
    from ai_platform_auth.db import migrate as migrate_auth
    from ai_platform_auth.models import Tenant, User
    from ai_platform_auth.passwords import hash_password
    from ai_platform_common.testing import temporary_database, test_database_admin_url
    from ai_platform_guardrails.db import migrate as migrate_guardrails
    from ai_platform_observability.db import migrate as migrate_observability
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from claims_onboarding.db import migrate as migrate_claims
    from claims_onboarding.ingestion.crypto import FileKeys, HashKeys
    from claims_onboarding.ingestion.pipeline import Ingestion
    from claims_onboarding.ingestion.storage import LocalStore

    os.environ["RECURRING_AUTO_ACCEPT_TENANTS"] = EVAL_TENANT
    migrations = [migrate_auth, migrate_observability, migrate_guardrails, migrate_claims]
    with tempfile.TemporaryDirectory() as store:
        ing = Ingestion(
            store=LocalStore(Path(store)),
            file_keys=FileKeys.from_env({"CLAIMS_FILE_KEYS": "recurring-eval-key-" + "f" * 40}),
            hash_keys=HashKeys.from_env({"CLAIMS_HASH_KEYS": "recurring-eval-key-" + "h" * 40}),
        )  # fmt: skip
        with temporary_database(
            test_database_admin_url(), migrations, prefix="recurring_eval"
        ) as url:
            engine = create_engine(url)
            try:
                with sessionmaker(engine)() as session:
                    tenant = Tenant(id=uuid.uuid4(), slug=EVAL_TENANT, name="Eval Org (synthetic)")
                    session.add(tenant)
                    session.flush()
                    pw = hash_password("synthetic-eval-pass-1")
                    users = {n: User(id=uuid.uuid4(), tenant_id=tenant.id, username=n,
                                     email=f"{n}@example.test", password_hash=pw, role=r)
                             for n, r in (("analyst", Role.ANALYST),
                                          ("manager", Role.ADMIN))}  # fmt: skip
                    session.add_all(users.values())
                    session.flush()
                    results = evaluate(session, TenantScope(tenant.id), ing, users["analyst"],
                                       users["manager"])  # fmt: skip
            finally:
                engine.dispose()
    text = render(results)
    sys.stdout.write(text + "\n")
    if args.write:
        RESULTS_MD.write_text(text + "\n", "utf-8")
        RESULTS_JSON.write_text(json.dumps(results, indent=1, sort_keys=True, default=str) + "\n",
                                "utf-8")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
