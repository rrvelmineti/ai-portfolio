"""The 50 hand-checked scenarios, one test each, and the properties of the file itself."""

from __future__ import annotations

from typing import Any

import pytest
from rewards_advisor.rules.golden import load_scenarios, run

SCENARIOS = load_scenarios()


def test_there_are_52_unique_scenarios_each_with_its_arithmetic() -> None:
    assert len(SCENARIOS) == 52  # the original 50 plus 2 for closed cards
    assert len({s["id"] for s in SCENARIOS}) == 52
    assert all(s["hand_calc"].strip() for s in SCENARIOS)


def test_the_set_covers_the_hard_cases() -> None:
    tags = {t for s in SCENARIOS for t in s["tags"]}
    assert {"cap", "shared-cap", "history", "period", "rotating", "selection", "channel",
            "merchant", "points", "unverified", "abstain", "annual", "invalid", "tie",
            "full-field", "closed", "excluded", "held"} <= tags  # fmt: skip
    assert sum(1 for s in SCENARIOS if s.get("cards") == "all") >= 6


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s["id"] for s in SCENARIOS])
def test_scenario(scenario: dict[str, Any]) -> None:
    outcome = run(scenario)
    assert outcome.passed, f"{scenario['id']} {scenario['question']}: {list(outcome.problems)}"
