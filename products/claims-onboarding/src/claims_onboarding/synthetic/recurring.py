"""Frozen recurring files for Phase 8 (``data/recurring``; ADR 0020): eight files for three
clients, built on the client's week-2 schema, each with an answer key.

    uv run python -m claims_onboarding.synthetic.recurring --write   # regenerate
    uv run python -m claims_onboarding.synthetic.recurring --check   # verify nothing drifted

The baseline a recurring file is compared with is the client's *corrected* week 1 and week 2
(every row with a planted error removed), so a clean file here has the baseline's size and no
rule failures. Each file is evaluated on its own against that baseline.

| client | file    | what is planted                              | expected            |
|--------|---------|----------------------------------------------|---------------------|
| CVH    | week 3  | nothing (clean)                              | auto-accepted       |
| CVH    | week 4  | row count x3                                 | exception           |
| HHP    | week 3  | one renamed column                           | exception           |
| HHP    | week 4  | service_date written in another format       | exception           |
| HHP    | week 5  | nothing (clean)                              | auto-accepted       |
| BWB    | week 3  | one added column                             | exception           |
| BWB    | week 4  | nothing (clean)                              | auto-accepted       |
| BWB    | week 5  | row count x1.8 (inside the 2x limit), else clean | auto-accepted   |
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Any

from claims_onboarding.synthetic.dictionary import DATA_DIR, SYNTHETIC_DIR
from claims_onboarding.synthetic.generate import AS_OF, Built, Planted, _columns, build_file
from claims_onboarding.synthetic.profiles import CLIENTS, Client

RECURRING_DIR = DATA_DIR / "recurring"
SPIKE = 3.0
NEAR_LIMIT = 1.8
RENAMED_HEADERS = {"provider_npi": "Rendering NPI"}
ADDED_COLUMN = ("Network Tier", "extra:network")
NEW_DATE_FORMAT = {"HHP": "DD/MM/YYYY"}  # service_date: MM-DD-YYYY becomes DD/MM/YYYY


@dataclass(frozen=True)
class Scenario:
    id: str
    code: str
    week: int
    kind: str  # clean | spike | rename | date_format | added | near_limit
    outcome: str  # auto_accepted | exception
    reasons: tuple[str, ...]  # the exception reason kinds the checks must raise

    @property
    def client(self) -> Client:
        return next(c for c in CLIENTS if c.code == self.code)


SCENARIOS: tuple[Scenario, ...] = (
    Scenario("cvh-w3-clean", "CVH", 3, "clean", "auto_accepted", ()),
    Scenario("cvh-w4-spike", "CVH", 4, "spike", "exception", ("drift_rows",)),
    Scenario("hhp-w3-rename", "HHP", 3, "rename", "exception", ("schema_renamed",)),
    Scenario("hhp-w4-date", "HHP", 4, "date_format", "exception", ("format_changed", "blockers")),
    Scenario("hhp-w5-clean", "HHP", 5, "clean", "auto_accepted", ()),
    Scenario("bwb-w3-added", "BWB", 3, "added", "exception", ("schema_added",)),
    Scenario("bwb-w4-clean", "BWB", 4, "clean", "auto_accepted", ()),
    Scenario("bwb-w5-near-limit", "BWB", 5, "near_limit", "auto_accepted", ()),
)  # fmt: skip


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _dump(obj: Any) -> bytes:  # noqa: ANN401 - JSON
    return (json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def corrected_rows(client: Client, week: int) -> int:
    """Rows of the client's week-1 or week-2 file once the rows with planted errors are removed
    (what a corrected resubmission, and so the baseline, holds)."""
    manifest = json.loads((SYNTHETIC_DIR / "manifest.json").read_text("utf-8"))
    entry = next(f for f in manifest["files"] if f["client"] == client.number and f["week"] == week)
    errors = json.loads((SYNTHETIC_DIR / entry["error_key"]["path"]).read_text("utf-8"))
    return int(entry["rows"]) - len({e["row"] for e in errors["errors"]})


def baseline_rows(client: Client) -> int:
    return round(median([corrected_rows(client, 1), corrected_rows(client, 2)]))


def planted_for(s: Scenario) -> Planted:
    base = baseline_rows(s.client)
    if s.kind == "clean":
        return Planted(rows=base)
    if s.kind == "spike":
        return Planted(rows=round(base * SPIKE))
    if s.kind == "near_limit":
        return Planted(rows=round(base * NEAR_LIMIT))
    if s.kind == "rename":
        target = next(iter(RENAMED_HEADERS))
        old = next(h for h, t in _columns(s.client, 2) if t == target)
        return Planted(rows=base, rename=(old, RENAMED_HEADERS[target]))
    if s.kind == "added":
        return Planted(rows=base, add_column=ADDED_COLUMN)
    if s.kind == "date_format":
        return Planted(rows=base, service_date_format=NEW_DATE_FORMAT[s.code])
    raise ValueError(s.kind)


def planted_changes(s: Scenario, planted: Planted) -> list[dict[str, Any]]:
    """The answer key's list of what was planted (headings and counts, no values)."""
    base = baseline_rows(s.client)
    out: list[dict[str, Any]] = []
    if planted.rename:
        target = next(iter(RENAMED_HEADERS))
        out.append({"kind": "renamed", "from": planted.rename[0], "to": planted.rename[1],
                    "field": target})  # fmt: skip
    if planted.add_column:
        out.append({"kind": "added", "header": planted.add_column[0]})
    if planted.service_date_format:
        out.append({"kind": "format_changed", "field": "service_date",
                    "from": s.client.date_format, "to": planted.service_date_format})  # fmt: skip
    if planted.rows and s.kind == "spike":
        out.append({"kind": "row_spike", "rows": planted.rows, "baseline": base,
                    "ratio": round(planted.rows / base, 2)})  # fmt: skip
    return out


def build(s: Scenario) -> tuple[Built, dict[str, Any]]:
    planted = planted_for(s)
    built = build_file(s.client, s.week, planted)
    key = {
        "scenario": s.id, "client": s.code, "week": s.week, "kind": s.kind,
        "expected_outcome": s.outcome, "expected_reasons": list(s.reasons),
        "planted_changes": planted_changes(s, planted),
        "rows": built.rows, "baseline_rows": baseline_rows(s.client),
        "row_ratio": round(built.rows / baseline_rows(s.client), 2),
        "as_of": AS_OF[s.week].isoformat(),
        "note": ("near the 2x row limit but inside it: must still be auto-accepted"
                 if s.kind == "near_limit" else ""),
    }  # fmt: skip
    return built, key


def generate(out_dir: Path = RECURRING_DIR) -> dict[str, Any]:
    """Write every file, key and the manifest to ``out_dir``."""
    entries = []
    for s in SCENARIOS:
        built, key = build(s)
        folder = out_dir / s.client.slug
        folder.mkdir(parents=True, exist_ok=True)
        name = f"week{s.week}{s.client.fmt.extension}"
        key_bytes = _dump(key)
        (folder / name).write_bytes(built.data)
        (folder / f"week{s.week}.recurring.json").write_bytes(key_bytes)
        entries.append({
            "scenario": s.id, "client": s.code, "week": s.week, "path": f"{s.client.slug}/{name}",
            "sha256": _sha(built.data), "bytes": len(built.data), "rows": built.rows,
            "key": {"path": f"{s.client.slug}/week{s.week}.recurring.json",
                    "sha256": _sha(key_bytes)},
        })  # fmt: skip
    manifest = {
        "note": "Synthetic recurring files (Phase 8). Built on each client's week-2 schema; see "
                "claims_onboarding/synthetic/recurring.py for what is planted in which file.",
        "files": entries,
    }  # fmt: skip
    (out_dir / "manifest.json").write_bytes(_dump(manifest))
    return manifest


def check(out_dir: Path = RECURRING_DIR) -> list[str]:
    """Problems found comparing the frozen files with a fresh generation (empty if none)."""
    problems: list[str] = []
    manifest_path = out_dir / "manifest.json"
    if not manifest_path.exists():
        return [f"{manifest_path} is missing"]
    frozen = json.loads(manifest_path.read_text("utf-8"))
    by_id = {f["scenario"]: f for f in frozen["files"]}
    for s in SCENARIOS:
        built, key = build(s)
        entry = by_id.get(s.id)
        if entry is None:
            problems.append(f"{s.id}: not in the manifest")
            continue
        for label, data, want in (("file", built.data, entry["sha256"]),
                                  ("key", _dump(key), entry["key"]["sha256"])):  # fmt: skip
            if _sha(data) != want:
                problems.append(f"{s.id}: a fresh {label} differs from the manifest")
        on_disk = (
            (out_dir / entry["path"]).read_bytes() if (out_dir / entry["path"]).exists() else b""
        )
        if _sha(on_disk) != entry["sha256"]:
            problems.append(f"{s.id}: the file on disk differs from the manifest")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if args.write:
        manifest = generate()
        sys.stdout.write(f"wrote {len(manifest['files'])} files to {RECURRING_DIR}\n")
        return 0
    problems = check()
    sys.stdout.write("\n".join(problems or ["ok: the frozen recurring files match"]) + "\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
