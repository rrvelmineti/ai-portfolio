"""Figure grounding (ADR 0036): an answer's figures must come from tool results."""

from __future__ import annotations

from typing import Any

import pytest
from ai_platform_guardrails.figures import check_figures, extract_figures, figures_in

BEST = {
    "best": "amex-blue-cash-preferred",
    "reward_usd": "60.00",
    "margin_over_runner_up_usd": 42,
    "runner_up": {"card": "citi-double-cash", "reward_usd": "18.00"},
    "rate_pct": 6,
}


def kinds(text: str) -> list[tuple[str, str]]:
    return [(f.kind, f.value) for f in extract_figures(text)]


@pytest.mark.parametrize(("text", "expect"), [
    ("You earn $60 back", [("money", "60")]),
    ("That is $1,234.50 a year", [("money", "1234.5")]),
    ("About $1.2k", [("money", "1200")]),
    ("60 dollars and USD 5", [("money", "60"), ("money", "5")]),
    ("6% on groceries, 1.5 percent elsewhere", [("percent", "6"), ("percent", "1.5")]),
    ("60,000 points or 50k miles", [("points", "60000"), ("points", "50000")]),
    ("worth 1.5 cents each", [("cents", "1.5")]),
    ("three cards, top 2, in 5 categories", []),  # plain counts are not figures
    ("a $5 dollars typo is one figure", [("money", "5")]),
    ("lose -$20", [("money", "20")]),
])  # fmt: skip
def test_what_counts_as_a_figure(text: str, expect: list[tuple[str, str]]) -> None:
    assert kinds(text) == expect


def test_values_compare_as_numbers_not_text() -> None:
    check = check_figures("The reward is $60 and the margin $42.0, at 6.00%.", [BEST])
    assert check.ok and check.checked == 3


def test_a_figure_the_tools_did_not_return_is_unsupported() -> None:
    check = check_figures("The reward is $61 and the margin is $42.", [BEST])
    assert [f.text for f in check.unsupported] == ["$61"] and not check.ok


def test_the_kind_matters_a_dollar_is_not_a_percent() -> None:
    assert not check_figures("It pays 60%.", [BEST]).ok  # tools say $60, not 60%
    assert not check_figures("It pays $6.", [BEST]).ok  # tools say 6%, not $6
    assert check_figures("It pays 6%.", [BEST]).ok


def test_arithmetic_the_model_did_itself_is_blocked() -> None:
    # 60 + 18 = 78 appears in no tool result
    assert [f.text for f in check_figures("Together that is $78.", [BEST]).unsupported] == ["$78"]


def test_figures_the_user_typed_may_be_echoed() -> None:
    assert check_figures("For your $500 of dining, $60 back.", [BEST], question="$500 on dining").ok
    assert not check_figures("For $500 of dining.", [BEST]).ok


def test_strings_with_their_unit_count_without_a_key_hint() -> None:
    assert check_figures(
        "It costs $95 a year at 2%.", [{"note": "Annual fee $95; base rate 2%"}]
    ).ok


def test_unitless_numbers_under_unlabelled_keys_back_nothing() -> None:
    assert not check_figures("It pays $7.", [{"score": 7, "rank": "7"}]).ok


@pytest.mark.parametrize(("key", "kind"), [
    ("reward_usd", "money"), ("annual_fee_usd", "money"), ("rate_pct", "percent"),
    ("earn_points_per_dollar", "points"), ("miles", "points"), ("cents_per_point", "cents"),
])  # fmt: skip
def test_the_key_says_what_a_number_is(key: str, kind: str) -> None:
    assert figures_in({key: 12.5}) == {(kind, "12.5")}


def test_lists_nested_results_and_odd_values_are_walked() -> None:
    data: Any = {"cards": [{"reward_usd": "3.00"}, {"reward_usd": "4"}], "ok": True, "none": None,
                 "gain_usd": "-12.5", "tuple": ({"rate_pct": 2},)}  # fmt: skip
    assert figures_in(data) == {("money", "3"), ("money", "4"), ("money", "12.5"),
                                ("percent", "2")}  # fmt: skip


def test_several_results_pool_their_figures() -> None:
    results = [{"reward_usd": "60.00"}, {"annual_fee_usd": "95.00"}]
    assert check_figures("$60 back, $95 fee.", results).ok
