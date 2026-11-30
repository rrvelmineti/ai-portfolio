"""Recurring feeds (Phase 8; ADR 0020): the pure parts. Schema drift for every change type, the
re-onboarding threshold, data drift for every flag and its boundary, and the configuration.
No database, no model."""

from __future__ import annotations

from pathlib import Path

import pytest
from claims_onboarding.recurring import config as cfg
from claims_onboarding.recurring import drift, schema
from claims_onboarding.recurring.config import Limits, RecurringConfigError
from claims_onboarding.recurring.schema import FileColumnInfo as F
from claims_onboarding.recurring.schema import VersionColumn as V

DATE = {"9-9-9": 1.0}
DATE_US = {"9/9/9": 1.0}
AMT = {"$9,9.9": 0.7, "$9.9": 0.3}
ID = {"A9": 1.0}
NAME = {"Aa Aa": 0.8, "Aa Aa Aa": 0.2}


def version() -> list[V]:
    return [V("Claim ID", 0, "claim_id", ID), V("Service Date", 1, "service_date", DATE),
            V("Billed", 2, "billed_amount", AMT), V("Member", 3, None, NAME)]  # fmt: skip


def kinds(d: schema.SchemaDiff) -> dict[str, int]:
    return {k: v for k, v in d.counts().items() if v}


# ---------------------------------------------------------------- schema drift


def test_an_identical_file_changes_nothing() -> None:
    d = schema.diff(version(), [F("claim id", 0, ID), F("SERVICE  DATE", 1, DATE),
                                F("Billed", 2, AMT), F("Member", 3, NAME)])  # fmt: skip
    assert kinds(d) == {"unchanged": 4} and d.changed == 0 and d.changed_share == 0
    assert [c.target_field for c in d.carries()] == ["claim_id", "service_date", "billed_amount"]
    assert d.needs_suggestion() == []  # (the unmapped Member column carries nothing)


def test_a_renamed_column_is_paired_by_position_and_shape() -> None:
    d = schema.diff(version(), [F("Claim ID", 0, ID), F("Date of Service", 1, DATE),
                                F("Billed", 2, AMT), F("Member", 3, NAME)])  # fmt: skip
    assert kinds(d) == {"unchanged": 3, "renamed": 1}
    (r,) = d.of(schema.RENAMED)
    assert (r.old_header, r.header, r.target_field) == (
        "Service Date",
        "Date of Service",
        "service_date",
    )
    assert d.needs_suggestion() == [r] and r.target_field not in [
        c.target_field for c in d.carries()
    ]


def test_a_renamed_column_whose_position_moved_is_paired_by_a_unique_shape() -> None:
    d = schema.diff(version(), [F("Region", 0, {"A": 1.0}), F("Claim ID", 1, ID),
                                F("Date of Service", 2, DATE), F("Billed", 3, AMT),
                                F("Member", 4, NAME)])  # fmt: skip
    assert kinds(d) == {"unchanged": 3, "renamed": 1, "added": 1}  # Region is new, the date renamed


def test_an_ambiguous_rename_is_a_removal_and_an_addition_not_a_guess() -> None:
    old = [V("D1", 0, "service_date", DATE), V("D2", 1, "paid_date", DATE)]
    new = [F("X1", 5, DATE), F("X2", 6, DATE)]  # two columns, two candidates each: can't tell
    d = schema.diff(old, new)
    assert kinds(d) == {"added": 2, "removed": 2}


def test_added_and_removed_columns() -> None:
    d = schema.diff(version(), [F("Claim ID", 0, ID), F("Service Date", 1, DATE),
                                F("Billed", 2, AMT), F("Plan", 3, {"A": 1.0}),
                                F("Notes", 4, {"a": 1.0})])  # fmt: skip
    # Member (unmapped) is gone, Plan takes its position with a different shape, Notes is new
    assert kinds(d) == {"unchanged": 3, "removed": 1, "added": 2}
    assert [c.header for c in d.of(schema.ADDED)] == ["Plan", "Notes"]
    assert d.of(schema.REMOVED)[0].old_header == "Member" and d.total == 5


def test_the_same_heading_with_another_shape_is_a_format_change_and_still_carries() -> None:
    d = schema.diff(version(), [F("Claim ID", 0, ID), F("Service Date", 1, DATE_US),
                                F("Billed", 2, AMT), F("Member", 3, NAME)])  # fmt: skip
    assert kinds(d) == {"unchanged": 3, "format_changed": 1}
    (c,) = d.of(schema.FORMAT_CHANGED)
    assert (c.target_field, c.old_shapes, c.new_shapes) == ("service_date", ("9-9-9",), ("9/9/9",))
    assert "service_date" in [x.target_field for x in d.carries()]  # carried, then reviewed
    assert d.needs_suggestion() == []  # no model: the heading is the same


def test_shapes_with_no_samples_never_look_like_a_format_change() -> None:
    d = schema.diff([V("A", 0, "claim_id", {})], [F("A", 0, ID)])
    assert kinds(d) == {"unchanged": 1}
    assert schema.same_shape({}, {"9": 1.0}) and not schema.same_shape({"9": 1.0}, {"A": 1.0})


@pytest.mark.parametrize(
    ("changed", "reonboarding"), [(0, False), (3, False), (4, True), (10, True)]
)
def test_the_threshold_is_exclusive_at_thirty_percent(changed: int, reonboarding: bool) -> None:
    old = [V(f"H{i}", i, f"f{i}", ID) for i in range(10)]
    new = [F(f"H{i}" if i >= changed else f"Changed {i}", i, ID if i >= changed else {"a": 1.0})
           for i in range(10)]  # fmt: skip
    d = schema.diff(old, new)
    assert d.changed == changed and d.total == 10
    assert d.reonboarding(0.30) is reonboarding  # exactly 30% (3 of 10) is not re-onboarding


def test_the_share_is_over_the_larger_of_the_two_column_counts() -> None:
    d = schema.diff([V("A", 0, "claim_id", ID)], [F("A", 0, ID), F("B", 1, ID), F("C", 2, ID)])
    assert d.total == 3 and d.changed == 2 and round(d.changed_share, 2) == 0.67


def test_shapes_keep_structure_and_drop_run_lengths_and_rare_shapes() -> None:
    assert schema.signature("2026-05-17") == "9-9-9" and schema.signature("ZG7525546") == "A9"
    assert schema.signature("$1,234.50") == "$9,9.9"
    values = ["2026-05-17"] * 9 + ["N/A"]
    assert schema.shapes_of(values) == {"9-9-9": 0.9}  # 'Aa/A' appears in 10%: below the floor
    assert schema.shapes_of([]) == {} and schema.shapes_of(["", "  "]) == {}
    assert schema.shapes_of(["a", "1"], min_share=0.4) == {"a": 0.5, "9": 0.5}


def test_the_diff_serialises_without_any_value() -> None:
    d = schema.diff(version(), [F("Claim ID", 0, ID), F("Date of Service", 1, DATE),
                                F("Billed", 2, AMT), F("Member", 3, NAME)])  # fmt: skip
    blob = d.to_json()
    assert blob["counts"]["renamed"] == 1 and blob["changed"] == 1  # type: ignore[index]
    assert {c["kind"] for c in blob["columns"]} == {"renamed"}  # type: ignore[attr-defined]


# ---------------------------------------------------------------- data drift

LIM = Limits()


def profile(rows: int = 1000, *, blank: float = 0.05, distinct: int = 12, ran: int = 40,
            failing: int = 2) -> dict[str, object]:  # fmt: skip
    return {"rows": rows, "rules_run": ran, "failing_rules": failing,
            "fields": {"claim_status": {"blank_share": blank, "distinct": distinct},
                       "claim_id": {"blank_share": 0.0, "distinct": rows}}}  # fmt: skip


BASE = [profile(1000), profile(1040), profile(960)]


def flags(current: dict[str, object], base: list[dict[str, object]] = BASE) -> list[str]:
    d = drift.compare(current, base, LIM)
    return [f"{f.kind}:{f.name}" if f.name else f.kind for f in d.flags]


def test_a_file_like_the_baseline_has_no_flags() -> None:
    d = drift.compare(profile(1010), BASE, LIM)
    assert d.flags == [] and not d.no_baseline and d.baseline_files == 3


@pytest.mark.parametrize(
    ("rows", "flagged"),
    [
        (1800, False),
        (2000, False),
        (2001, True),
        (3000, True),
        (500, False),
        (499, True),
        (100, True),
    ],
)
def test_the_row_band_and_its_boundaries(rows: int, flagged: bool) -> None:
    assert ("drift_rows" in flags(profile(rows))) is flagged  # 1.8x is inside, 3x is out


def test_a_blank_share_that_moved_is_flagged_by_field() -> None:
    assert flags(profile(blank=0.30)) == ["drift_blank:claim_status"]
    assert flags(profile(blank=0.14)) == []  # 0.09 away: inside the limit
    assert flags(profile(blank=0.0)) == []  # 0.05 away


def test_a_low_cardinality_field_whose_distinct_count_jumped_is_flagged() -> None:
    assert flags(profile(distinct=40)) == ["drift_distinct:claim_status"]
    assert flags(profile(distinct=3)) == ["drift_distinct:claim_status"]
    assert flags(profile(distinct=20)) == []


def test_identifier_like_fields_are_not_checked_for_distinct_counts() -> None:
    # claim_id's distinct count follows the row count (1000 -> 1800) and must not be flagged
    assert "drift_distinct:claim_id" not in flags(profile(1800))


def test_a_rise_in_the_share_of_failing_rules_is_flagged() -> None:
    assert flags(profile(failing=12)) == ["drift_failed_rules"]  # 30% vs 5%
    assert flags(profile(failing=5)) == []  # 12.5% vs 5%: 0.075 up
    assert flags(profile(failing=0)) == []  # fewer failures is not drift


def test_fewer_than_the_minimum_baseline_files_is_no_baseline_and_not_drift() -> None:
    d = drift.compare(profile(9999), BASE[:1], LIM)
    assert d.no_baseline and d.flags == [] and d.baseline_files == 1
    assert drift.compare(profile(), [], LIM).no_baseline


def test_only_the_newest_baseline_files_count_and_the_median_resists_one_outlier() -> None:
    old_outlier = [profile(1000), profile(1000), profile(1000), profile(10)]  # 4th is dropped
    assert drift.compare(profile(1010), old_outlier, LIM).flags == []
    one_bad = [profile(1000), profile(10), profile(1000)]  # median 1000
    assert drift.compare(profile(1010), one_bad, LIM).flags == []


def test_the_drift_report_is_counts_only() -> None:
    blob = drift.compare(profile(3000, blank=0.4), BASE, LIM).to_json()
    assert blob["baseline_files"] == 3 and {f["kind"] for f in blob["flags"]} >= {"drift_rows"}
    text = str(blob)
    assert all(token not in text for token in ("claim_id'", "12345", "@"))  # no values, only counts


# ---------------------------------------------------------------- configuration


def test_the_shipped_defaults_are_the_agreed_ones() -> None:
    lim = cfg.load()
    assert (lim.baseline_max, lim.baseline_min, lim.max_changed_share) == (3, 2, 0.30)
    assert (lim.rows_low, lim.rows_high, lim.blank_delta) == (0.5, 2.0, 0.10)
    assert (lim.distinct_low, lim.distinct_high, lim.failed_rule_delta) == (0.5, 2.0, 0.10)
    assert lim == Limits()  # the file and the code defaults agree


def test_limits_are_configurable_and_validated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "r.yaml"
    path.write_text("baseline: {max_files: 5, min_files: 3}\nschema: {max_changed_share: 0.4}\n")
    lim = cfg.load(path)
    assert (lim.baseline_max, lim.baseline_min, lim.max_changed_share) == (5, 3, 0.4)
    monkeypatch.setenv("RECURRING_CONFIG", str(path))
    assert cfg.load().baseline_max == 5  # the environment names the file
    for bad in ("baseline: {max_files: 1, min_files: 2}", "schema: {max_changed_share: 1.5}",
                "drift: {rows: {low: 1.2, high: 2}}", "drift: {distinct: {max_checked: 0}}",
                "baseline: [not, a, map]"):  # fmt: skip
        path.write_text(bad)
        with pytest.raises(RecurringConfigError):
            cfg.load(path)
    with pytest.raises(RecurringConfigError, match="can't read"):
        cfg.load(tmp_path / "missing.yaml")


def test_auto_accept_is_default_deny_and_names_tenants() -> None:
    assert cfg.auto_accept_tenants({}) == frozenset()
    assert cfg.auto_accept_tenants({"RECURRING_AUTO_ACCEPT_TENANTS": " demo, acme ,,"}) == {
        "demo", "acme"}  # fmt: skip
