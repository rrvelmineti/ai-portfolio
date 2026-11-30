"""Limits for recurring files, from ``recurring.yaml`` (or ``RECURRING_CONFIG``), validated at
load time so a typo fails there and not in the middle of a file.

Auto-accept is separate and default-deny: it happens only for the tenants named in
``RECURRING_AUTO_ACCEPT_TENANTS`` (comma-separated slugs), like HubSpot's tenant list."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

DEFAULT_PATH = Path(__file__).with_name("recurring.yaml")


class RecurringConfigError(ValueError):
    """The limits file is wrong (the message says what)."""


@dataclass(frozen=True)
class Limits:
    baseline_max: int = 3
    baseline_min: int = 2
    max_changed_share: float = 0.30
    shape_min_share: float = 0.15
    rows_low: float = 0.5
    rows_high: float = 2.0
    blank_delta: float = 0.10
    distinct_low: float = 0.5
    distinct_high: float = 2.0
    distinct_max_checked: int = 50
    failed_rule_delta: float = 0.10

    def problems(self) -> list[str]:
        bad: list[str] = []
        if not 1 <= self.baseline_min <= self.baseline_max:
            bad.append("baseline: need 1 <= min_files <= max_files")
        if not 0 < self.max_changed_share < 1:
            bad.append("schema.max_changed_share must be between 0 and 1")
        if not 0 < self.shape_min_share < 1:
            bad.append("schema.shape_min_share must be between 0 and 1")
        if not 0 < self.rows_low < 1 < self.rows_high:
            bad.append("drift.rows: need 0 < low < 1 < high")
        if not 0 < self.distinct_low < 1 < self.distinct_high:
            bad.append("drift.distinct: need 0 < low < 1 < high")
        if not 0 < self.blank_delta < 1 or not 0 < self.failed_rule_delta < 1:
            bad.append("drift deltas must be between 0 and 1")
        if self.distinct_max_checked < 1:
            bad.append("drift.distinct.max_checked must be at least 1")
        return bad


def _num(section: Mapping[str, Any], key: str, default: float) -> float:
    return float(section.get(key, default))


def load(path: Path | str | None = None) -> Limits:
    where = Path(path or os.environ.get("RECURRING_CONFIG") or DEFAULT_PATH)
    try:
        raw: Any = yaml.safe_load(where.read_text("utf-8")) or {}
        base, schema, drift = raw.get("baseline", {}), raw.get("schema", {}), raw.get("drift", {})
        rows, distinct = drift.get("rows", {}), drift.get("distinct", {})
        limits = Limits(
            baseline_max=int(base.get("max_files", 3)), baseline_min=int(base.get("min_files", 2)),
            max_changed_share=_num(schema, "max_changed_share", 0.30),
            shape_min_share=_num(schema, "shape_min_share", 0.15),
            rows_low=_num(rows, "low", 0.5), rows_high=_num(rows, "high", 2.0),
            blank_delta=_num(drift, "blank_share_delta", 0.10),
            distinct_low=_num(distinct, "low", 0.5), distinct_high=_num(distinct, "high", 2.0),
            distinct_max_checked=int(distinct.get("max_checked", 50)),
            failed_rule_delta=_num(drift, "failed_rule_share_delta", 0.10),
        )  # fmt: skip
    except (OSError, AttributeError, TypeError, ValueError, yaml.YAMLError) as exc:
        raise RecurringConfigError(f"can't read {where.name}: {type(exc).__name__}") from None
    if problems := limits.problems():
        raise RecurringConfigError("; ".join(problems))
    return limits


def auto_accept_tenants(environ: Mapping[str, str] | None = None) -> frozenset[str]:
    """The tenants (slugs) where a clean recurring file may be accepted without a person."""
    raw = (environ if environ is not None else os.environ).get("RECURRING_AUTO_ACCEPT_TENANTS", "")
    return frozenset(s.strip() for s in raw.split(",") if s.strip())
