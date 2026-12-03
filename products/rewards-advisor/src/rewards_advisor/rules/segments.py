"""The earning segments of one card for one spending line, built from the engine's own rules.

The wallet optimiser plans a year of spending. For each card and each line of spending it needs
the list of "ways to earn" (a rate, and the cap that bounds it). Which rules apply is decided by
``engine.eligible_rules``, the same function the engine earns with, so the optimiser can never
disagree with the engine about eligibility. Rates are dollars earned per dollar spent (points are
turned into dollars at the card's cents-per-point); caps are annual dollars of spending.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from rewards_advisor.rules.engine import DEFAULT, Options, eligible_rules
from rewards_advisor.rules.models import Card, Period, Purchase, Rule, Status
from rewards_advisor.rules.taxonomy import covers

#: even spending across the year turns a monthly or quarterly cap into an annual one
ANNUAL_FACTOR: dict[Period, int] = {Period.MONTH: 12, Period.QUARTER: 4, Period.YEAR: 1}


@dataclass(frozen=True)
class Segment:
    card_id: str
    rule_id: str  # a rule id, or "base"
    usd_per_dollar: Decimal
    cap_key: str | None  # the rule id, or the card's cap group
    cap_annual: Decimal | None  # dollars of spending per year at this rate
    selection_category: str | None  # the rule category the holder must have chosen
    choose_count: int


def usd_per_unit(card: Card) -> Decimal:
    """Dollars per reward unit: 1 for cash, the card's cents-per-point / 100 for points."""
    if card.reward_unit == "points" and card.point_value is not None:
        return card.point_value.cents / Decimal(100)
    return Decimal(1)


def _selection_category(rule: Rule, probe: Purchase) -> str | None:
    if rule.selection is None:
        return None
    return next(c for c in rule.categories if covers(c, probe.category))


def earning_segments(card: Card, probe: Purchase, opts: Options = DEFAULT) -> list[Segment] | None:
    """Every way ``card`` can earn on a line like ``probe``, or None if the card cannot be priced
    (its base rate is unverified and the caller has not opted in)."""
    if card.base.status is Status.UNVERIFIED and not opts.include_unverified:
        return None
    unit = usd_per_unit(card)
    segments = [Segment(card.id, "base", card.base.rate * unit, None, None, None, 1)]
    for rule in eligible_rules(card, probe, opts).rules:
        cap = rule.cap or (card.cap_groups[rule.cap_group] if rule.cap_group else None)
        key = rule.id if rule.cap is not None else rule.cap_group
        segments.append(
            Segment(
                card.id,
                rule.id,
                rule.rate * unit,
                key,
                cap.amount * ANNUAL_FACTOR[cap.period] if cap else None,
                _selection_category(rule, probe),
                rule.choose_count,
            )
        )
    return segments
