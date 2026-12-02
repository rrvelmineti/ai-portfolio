"""Engine behaviour that the golden set does not pin down, and the invariants it must keep."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from rewards_advisor.rules import (
    Options,
    Purchase,
    annual_net,
    best_card,
    get_card,
    load_cards,
    normalize_category,
    reward_for,
)
from rewards_advisor.rules.taxonomy import CATEGORIES, covers

D = date(2026, 12, 10)


def buy(amount: str, category: str, **kw: object) -> Purchase:
    return Purchase.model_validate({"amount": amount, "category": category, "on": D, **kw})


def test_taxonomy_phrases_and_hierarchy() -> None:
    assert normalize_category("Restaurant") == "dining"
    assert normalize_category("gas station") == "gas"
    assert normalize_category("rental car") == "car_rental"
    assert normalize_category("fast_food") == "fast_food"
    assert normalize_category("dining") == "dining"
    assert normalize_category("pizza night") is None
    assert covers("travel", "flights") and covers("dining", "fast_food")
    assert not covers("fast_food", "dining") and not covers("flights", "travel")
    assert covers("*", "other")


def test_a_rule_on_a_parent_does_not_leak_to_a_child_rule_and_back() -> None:
    cash_plus = get_card("usbank_cash_plus")
    fast = reward_for(cash_plus, buy("100", "fast_food"))
    assert fast.usd == Decimal("5.00")  # 5% choice assumed
    dining = reward_for(cash_plus, buy("100", "dining"))
    assert dining.usd == Decimal("2.00")  # only the 2% everyday choice covers sit-down dining


def test_money_is_exact_decimal() -> None:
    card = get_card("citi_double_cash")
    r = reward_for(card, buy("0.10", "other"))
    assert r.usd == Decimal("0.00") and r.units == Decimal("0.0020")
    r = reward_for(card, buy("33.33", "other"))
    assert r.usd == Decimal("0.67")  # 0.6666 rounds half up


def test_purchases_in_any_order_give_the_same_cap_use() -> None:
    card = get_card("amex_blue_cash_preferred")
    early = buy("5900", "groceries", on=date(2026, 2, 1))
    late = buy("5900", "groceries", on=date(2026, 6, 1))
    target = buy("200", "groceries", on=date(2026, 6, 10))
    a = reward_for(card, target, [early, late])
    b = reward_for(card, target, [late, early])
    assert a.usd == b.usd == Decimal("2.00")  # cap already spent: 1% of 200


def test_portions_add_up_and_never_exceed_the_amount() -> None:
    for card in load_cards():
        for category in CATEGORIES:
            for channel in (None, "portal"):
                r = reward_for(
                    card,
                    buy("1234.56", category, channel=channel),
                    opts=Options(include_unverified=True),
                )
                assert sum(p.amount for p in r.portions) == Decimal("1234.56"), (card.id, category)


def test_more_spend_never_earns_less() -> None:
    for card in load_cards():
        low = reward_for(card, buy("100", "dining"), opts=Options(include_unverified=True))
        high = reward_for(card, buy("1000", "dining"), opts=Options(include_unverified=True))
        assert high.usd is not None and low.usd is not None and high.usd >= low.usd


def test_no_card_earns_more_than_its_best_rate() -> None:
    for card in load_cards():
        best = max([card.base.rate, *(r.rate for r in card.rules)])
        r = reward_for(card, buy("1000", "dining"), opts=Options(include_unverified=True))
        assert r.units is not None and r.units <= Decimal(1000) * best


def test_ranking_order_ties_and_unpriceable_last() -> None:
    cards = [
        get_card(i)
        for i in ("wf_active_cash", "citi_double_cash", "apple_card", "capone_quicksilver")
    ]
    ranking = best_card(buy("100", "other"), cards)
    assert [r.card_id for r in ranking.results] == [
        "citi_double_cash", "wf_active_cash", "capone_quicksilver", "apple_card",
    ]  # fmt: skip
    assert ranking.best is not None and ranking.best.usd == Decimal("2.00")
    assert not ranking.results[-1].computable and ranking.results[-1].usd is None
    only_apple = best_card(buy("100", "other"), [get_card("apple_card")])
    assert only_apple.best is None


def test_the_annual_fee_breaks_ties_not_the_total() -> None:
    cards = [get_card("amex_gold"), get_card("citi_strata_premier")]
    ranking = best_card(buy("100", "dining", on=D), cards)
    assert ranking.results[0].card_id == "amex_gold"  # 4x beats 3x despite the fee
    tie = best_card(
        buy("400", "hotels", channel="portal"),
        [get_card("capone_venture_x"), get_card("citi_strata_premier")],
    )
    assert tie.results[0].card_id == "citi_strata_premier"  # $40 each; $95 < $395


def test_warnings_carry_every_assumption() -> None:
    codes = {
        w.code for w in reward_for(get_card("chase_freedom_flex"), buy("100", "groceries")).warnings
    }
    assert "activation" in codes
    codes = {
        w.code for w in reward_for(get_card("bofa_customized_cash"), buy("100", "dining")).warnings
    }
    assert "selection_assumed" in codes
    codes = {
        w.code for w in reward_for(get_card("costco_anywhere_visa"), buy("100", "gas")).warnings
    }
    assert {"membership"} <= codes
    codes = {
        w.code for w in reward_for(get_card("amazon_prime_visa"), buy("100", "other")).warnings
    }
    assert "merchant_unknown" in codes
    codes = {
        w.code for w in reward_for(get_card("citi_custom_cash"), buy("100", "dining")).warnings
    }
    assert "closed_to_new" in codes
    codes = {w.code for w in reward_for(get_card("amex_gold"), buy("100", "dining")).warnings}
    assert "points_valued" in codes
    codes = {
        w.code
        for w in reward_for(
            get_card("apple_card"), buy("100", "dining"), opts=Options(include_unverified=True)
        ).warnings
    }
    assert {"fee_unverified", "unverified_applied"} <= codes


def test_selections_are_validated_even_when_the_purchase_does_not_match() -> None:
    card = get_card("usbank_cash_plus")
    with pytest.raises(ValueError, match="no such rule"):
        reward_for(
            card,
            buy("10", "other"),
            opts=Options(selections={"usbank_cash_plus:nope": ("dining",)}),
        )
    with pytest.raises(ValueError, match="not categories"):
        reward_for(
            card,
            buy("10", "other"),
            opts=Options(selections={"usbank_cash_plus:two_pct_choice": ("flights",)}),
        )
    # a selection for another card is ignored here
    assert reward_for(
        card, buy("10", "other"), opts=Options(selections={"citi_custom_cash:x": ("a", "b")})
    ).usd == Decimal("0.10")


def test_annual_net_and_its_gaps() -> None:
    card = get_card("amex_blue_cash_preferred")
    assert annual_net(card, []).net_usd == Decimal("-95")
    apple = annual_net(get_card("apple_card"), [buy("100", "other")])
    assert apple.gross_usd is None and apple.net_usd is None
    flex = annual_net(get_card("chase_freedom_flex"), [buy("100", "groceries")])
    assert {w.code for w in flex.warnings} >= {"activation"}


def test_unknown_inputs_are_refused_not_guessed() -> None:
    with pytest.raises(ValueError, match="unknown category"):
        buy("10", "crypto")
    with pytest.raises(ValueError):
        buy("0", "dining")
    with pytest.raises(ValueError):
        buy("-5", "dining")


def test_a_closed_card_is_excluded_unless_the_user_holds_it() -> None:
    cards = [get_card("citi_custom_cash"), get_card("costco_anywhere_visa")]
    plain = best_card(buy("60", "gas"), cards)
    assert [r.card_id for r in plain.results] == ["costco_anywhere_visa"]
    assert [(e.card_id, e.reason) for e in plain.excluded] == [
        ("citi_custom_cash", "closed to new applicants and not held")
    ]
    held = best_card(
        buy("60", "gas"), cards, opts=Options(held_cards=frozenset({"citi_custom_cash"}))
    )
    assert held.results[0].card_id == "citi_custom_cash" and held.excluded == ()
    assert "closed_to_new" in {w.code for w in held.results[0].warnings}
    # asking for the card by name still prices it
    assert reward_for(get_card("citi_custom_cash"), buy("60", "gas")).usd == Decimal("3.00")
    assert best_card(buy("60", "gas"), [get_card("citi_custom_cash")]).best is None
