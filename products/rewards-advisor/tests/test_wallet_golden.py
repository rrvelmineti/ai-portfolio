"""The hand-worked wallet scenarios (the old README's sample and five new ones)."""

from __future__ import annotations

from typing import Any

import pytest
from rewards_advisor.wallet.golden import load_wallet_scenarios, run_wallet
from rewards_advisor.wallet.report import WALLET_RESULTS_PATH, render

SCENARIOS = load_wallet_scenarios()


def test_the_set_is_the_readme_sample_plus_five_with_their_arithmetic() -> None:
    assert [s["id"] for s in SCENARIOS] == ["w00", "w01", "w02", "w03", "w04", "w05"]
    assert all(s["hand_calc"].strip() for s in SCENARIOS)
    readme = SCENARIOS[0]["expect"]
    assert readme["baseline"] == "454.00"
    assert [p["net"] for p in readme["points"]] == ["483.00", "634.00", "737.00", "761.00"]


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s["id"] for s in SCENARIOS])
def test_scenario(scenario: dict[str, Any]) -> None:
    assert run_wallet(scenario) == [], scenario["question"]


def test_the_committed_results_page_is_current() -> None:
    assert WALLET_RESULTS_PATH.read_text("utf-8") == render(), "run scripts/wallet_report.py"
