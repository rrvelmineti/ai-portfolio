"""Data drift: a file's counts against the client's last accepted files (pure; no I/O).

A profile is counts only: the number of rows, per mapped field the blank share and the
distinct count, and how many rules failed. Nothing here sees or keeps a value.

Flags (each with the numbers that caused it):
- ``drift_rows``: the row count is outside ``rows.low``..``rows.high`` times the baseline median;
- ``drift_blank``: a field's blank share moved by more than ``blank_share_delta``;
- ``drift_distinct``: a low-cardinality field's distinct count is outside its band (identifier-like
  fields are skipped: their distinct count just follows the row count);
- ``drift_failed_rules``: the share of rules failing rose by more than ``failed_rule_share_delta``.

Fewer than ``baseline.min_files`` baseline files is not drift but a missing baseline
(``no_baseline``): a file is never auto-accepted without one.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from claims_onboarding.recurring.config import Limits

Profile = Mapping[str, Any]  # {"rows": int, "fields": {f: {"blank_share", "distinct"}}, ...}


@dataclass
class Flag:
    kind: str
    name: str | None = None  # the mapped field, for field-level flags
    detail: dict[str, float | int] = field(default_factory=dict)


@dataclass
class Drift:
    baseline_files: int
    flags: list[Flag] = field(default_factory=list)
    no_baseline: bool = False

    def to_json(self) -> dict[str, Any]:
        return {"baseline_files": self.baseline_files, "no_baseline": self.no_baseline,
                "flags": [{"kind": f.kind, "field": f.name, "detail": f.detail}
                          for f in self.flags]}  # fmt: skip


def failed_rule_share(profile: Profile) -> float:
    ran = int(profile.get("rules_run", 0))
    return int(profile.get("failing_rules", 0)) / ran if ran else 0.0


def compare(current: Profile, baseline: Sequence[Profile], limits: Limits) -> Drift:
    """Flag where ``current`` is outside the limits relative to ``baseline`` (newest first;
    at most ``baseline_max`` are used)."""
    used = list(baseline)[: limits.baseline_max]
    result = Drift(baseline_files=len(used))
    if len(used) < limits.baseline_min:
        result.no_baseline = True
        return result
    base_rows = median(int(p.get("rows", 0)) for p in used)
    rows = int(current.get("rows", 0))
    if base_rows > 0:
        ratio = rows / base_rows
        if not limits.rows_low <= ratio <= limits.rows_high:
            detail = {"rows": rows, "baseline": base_rows, "ratio": round(ratio, 2)}
            result.flags.append(Flag("drift_rows", None, detail))
    cur_fields: Mapping[str, Any] = current.get("fields", {})
    for name in sorted(cur_fields):
        history = [p["fields"][name] for p in used if name in p.get("fields", {})]
        if len(history) < limits.baseline_min:
            continue
        mid_blank = median(float(h["blank_share"]) for h in history)
        blank = float(cur_fields[name]["blank_share"])
        if abs(blank - mid_blank) > limits.blank_delta:
            detail = {"blank_share": round(blank, 3), "baseline": round(mid_blank, 3)}
            result.flags.append(Flag("drift_blank", name, detail))
        mid_distinct = median(int(h["distinct"]) for h in history)
        if 0 < mid_distinct <= limits.distinct_max_checked:
            ratio = int(cur_fields[name]["distinct"]) / mid_distinct
            if not limits.distinct_low <= ratio <= limits.distinct_high:
                result.flags.append(Flag("drift_distinct", name, {
                    "distinct": int(cur_fields[name]["distinct"]), "baseline": mid_distinct,
                    "ratio": round(ratio, 2)}))  # fmt: skip
    share = failed_rule_share(current)
    base_share = median(failed_rule_share(p) for p in used)
    if share - base_share > limits.failed_rule_delta:
        detail = {"share": round(share, 3), "baseline": round(base_share, 3)}
        result.flags.append(Flag("drift_failed_rules", None, detail))
    return result
