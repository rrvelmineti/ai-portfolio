"""The wallet optimiser: the old app's tests, closed cards, solver-engine agreement, limits."""

from __future__ import annotations

import random
import subprocess
import sys
import time
from collections.abc import Mapping
from decimal import Decimal

import pytest
from rewards_advisor.rules import load_cards
from rewards_advisor.rules.taxonomy import CATEGORIES
from rewards_advisor.wallet import (
    WalletError,
    WalletRequest,
    lines_from,
    optimize_wallet,
    wallet_curve,
)

OLD8 = [
    "amex_blue_cash_everyday",
    "amex_blue_cash_preferred",
    "bofa_customized_cash",
    "capone_savor",
    "chase_freedom_unlimited",
    "citi_custom_cash",
    "citi_double_cash",
    "wf_active_cash",
]
TYPICAL = {
    "groceries": 6000, "dining": 3600, "gas": 1800, "travel": 2000,
    "streaming": 300, "drugstore": 600, "online_shopping": 2400, "other": 6000,
}  # fmt: skip


def req(spend: Mapping[str, float], **kw: object) -> WalletRequest:
    kw.setdefault("allowed_cards", OLD8)
    kw.setdefault("held_cards", ("citi_custom_cash",))
    return WalletRequest(spend=lines_from(spend), **kw)  # type: ignore[arg-type]


# ---- the old app's tests, ported onto the engine-backed optimiser -------------------------------


def test_respects_the_wallet_limit() -> None:
    for m in (1, 2, 3):
        assert len(optimize_wallet(req(TYPICAL, max_cards=m)).cards) <= m


def test_more_cards_never_worse() -> None:
    nets = [p.result.net_usd for p in wallet_curve(req(TYPICAL), 4)]
    assert all(b >= a for a, b in zip(nets, nets[1:], strict=False))


def test_beats_the_flat_baseline() -> None:
    result = optimize_wallet(req(TYPICAL, max_cards=3))
    assert result.net_usd > result.baseline_usd == Decimal("454.00")
    assert result.gain_vs_baseline_usd == result.net_usd - result.baseline_usd


def test_a_fee_card_is_skipped_when_it_does_not_pay() -> None:
    result = optimize_wallet(req({"groceries": 1000, "other": 5000}, max_cards=2))
    assert "amex_blue_cash_preferred" not in [c.card_id for c in result.cards]


def test_hassle_cost_shrinks_the_wallet() -> None:
    big = optimize_wallet(req(TYPICAL, max_cards=4))
    small = optimize_wallet(req(TYPICAL, max_cards=4, hassle_cost=60))
    assert len(small.cards) <= len(big.cards)
    assert small.objective_usd == small.net_usd - small.hassle_cost


def test_one_flat_card_for_a_flat_spender() -> None:
    result = optimize_wallet(req({"other": 10000}, max_cards=1))
    assert result.net_usd == Decimal("200.00")


def test_the_best_single_card_is_not_in_the_best_pair() -> None:
    """The old README's point: picking cards one at a time (greedy) gives the wrong answer."""
    one, two = (p.result for p in wallet_curve(req(TYPICAL), 2))
    assert [c.card_id for c in one.cards] == ["amex_blue_cash_preferred"]
    assert "amex_blue_cash_preferred" not in [c.card_id for c in two.cards]


# ---- closed, unverified and unknown cards ----------------------------------------------------


def test_a_closed_card_is_only_used_when_held() -> None:
    spend = {"groceries": 6000}
    without = optimize_wallet(req(spend, max_cards=1, held_cards=()))
    assert "citi_custom_cash" not in [c.card_id for c in without.cards]
    assert [(e.card_id, e.reason) for e in without.excluded] == [
        ("citi_custom_cash", "closed to new applicants and not held")
    ]
    held = optimize_wallet(req(spend, max_cards=1))
    assert [c.card_id for c in held.cards] == ["citi_custom_cash"] and held.excluded == ()


def test_a_card_with_an_unverified_base_rate_is_excluded_unless_asked_for() -> None:
    result = optimize_wallet(
        WalletRequest(
            spend=lines_from({"other": 1000}), allowed_cards=("apple_card", "citi_double_cash")
        )
    )
    assert [e.card_id for e in result.excluded] == ["apple_card"]
    opted = optimize_wallet(
        WalletRequest(
            spend=lines_from({"other": 1000}),
            allowed_cards=("apple_card",),
            include_unverified=True,
        )
    )
    assert [c.card_id for c in opted.cards] == ["apple_card"]


def test_bad_requests_are_refused_not_guessed() -> None:
    with pytest.raises(WalletError, match="unknown cards"):
        optimize_wallet(req({"other": 100}, allowed_cards=("nope",)))
    with pytest.raises(WalletError, match="no cards available"):
        optimize_wallet(req({"other": 100}, allowed_cards=("citi_custom_cash",), held_cards=()))
    with pytest.raises(WalletError, match="required cards that cannot be used"):
        optimize_wallet(
            req(
                {"other": 100},
                allowed_cards=("citi_custom_cash", "citi_double_cash"),
                required_cards=("citi_custom_cash",),
                held_cards=(),
            )
        )
    with pytest.raises(WalletError, match="required card is not among"):
        optimize_wallet(req({"other": 100}, required_cards=("amex_gold",)))
    with pytest.raises(WalletError, match="no spending"):
        optimize_wallet(req({"other": 0}))
    with pytest.raises(ValueError, match="unknown category"):
        lines_from({"crypto": 5})


def test_a_required_card_is_held_even_when_it_costs_more_than_it_earns() -> None:
    result = optimize_wallet(
        req({"other": 1000}, max_cards=2, required_cards=("amex_blue_cash_preferred",))
    )
    assert "amex_blue_cash_preferred" in [c.card_id for c in result.cards]


def test_fixed_selections_are_honoured() -> None:
    key = "citi_custom_cash:top_category_5pct"
    result = optimize_wallet(
        req(
            {"dining": 4000, "groceries": 6000},
            max_cards=1,
            allowed_cards=("citi_custom_cash",),
            selections={key: ("dining",)},
        )
    )
    assert result.cards[0].selections == {"top_category_5pct": ("dining",)}
    assert result.net_usd == Decimal("260.00")  # 4000*5% + 6000*1%


def test_channel_and_merchant_lines_match_the_engines_rules() -> None:
    spend = WalletRequest.model_validate(
        {
            "spend": [{"category": "hotels", "annual": "4000", "channel": "portal"}],
            "max_cards": 1,
            "allowed_cards": ["citi_strata_premier", "citi_double_cash"],
        }
    )
    result = optimize_wallet(spend)
    assert [c.card_id for c in result.cards] == ["citi_strata_premier"]  # 10x on portal hotels
    assert result.net_usd == Decimal("305.00")  # 4000*10 points = 400 - 95 fee


# ---- the solver and the engine agree --------------------------------------------------------


def test_the_solver_and_the_engine_agree_on_random_spending() -> None:
    rng = random.Random(20261203)
    ids = [c.id for c in load_cards() if c.open_to_new_applicants and not c.unverified_terms()]
    cats = [c for c in CATEGORIES if c != "fast_food"]
    for _ in range(10):
        spend = {c: rng.randrange(0, 40) * 250 for c in rng.sample(cats, rng.randrange(2, 9))}
        if not any(spend.values()):
            continue
        request = req(
            spend,
            allowed_cards=tuple(rng.sample(ids, rng.randrange(4, 10))),
            max_cards=rng.randrange(1, 4),
            held_cards=(),
        )
        result = optimize_wallet(request)
        assert result.warnings == (), (spend, result.warnings)  # solver and engine within $0.05
        assert sum(a.amount for a in result.allocations) == sum(ln.annual for ln in request.spend)
        assert result.net_usd == result.gross_usd - result.annual_fees


def test_all_25_cards_solve_in_reasonable_time() -> None:
    start = time.monotonic()
    result = optimize_wallet(
        WalletRequest(spend=lines_from(TYPICAL), max_cards=4, held_cards=("citi_custom_cash",))
    )
    assert time.monotonic() - start < 20
    assert len(result.cards) <= 4 and result.warnings == ()


# ---- scipy is only loaded when a wallet is solved ------------------------------------------


def test_the_api_starts_and_serves_without_importing_scipy() -> None:
    code = (
        "import sys\n"
        "from fastapi.testclient import TestClient\n"
        "from rewards_advisor.app import create_app\n"
        "from rewards_advisor.settings import RewardsSettings\n"
        "settings = RewardsSettings(database_url=None, app_env='dev')\n"
        "client = TestClient(create_app(settings=settings))\n"
        "assert client.get('/healthz').status_code == 200\n"
        "assert 'scipy' not in sys.modules, 'scipy was imported at start-up'\n"
        "body = {'spend': [{'category': 'other', 'annual': '1000'}], 'max_cards': 1}\n"
        "r = client.post('/v1/wallet', json=body)\n"
        "assert r.status_code == 200 and 'scipy' in sys.modules\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=120, check=False
    )  # noqa: S603
    assert done.returncode == 0, done.stderr[-800:]
