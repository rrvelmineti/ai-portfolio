"""The rules engine: the single source of truth for every reward number.

The model never calculates a reward. It picks a category and calls this module, which
returns dollars, the rule that earned them and the assumptions behind them. Everything is
``Decimal``; nothing here calls a model or the network.

How a purchase earns on one card:

1. Every rule that applies is collected (category, channel, merchant, rotating quarter,
   selection, status). The best rate that still has room under its cap earns first; what
   does not fit moves to the next-best rule, and finally to the card's base rate. Rates do
   not stack: a purchase earns the single best applicable rate for each dollar.
2. Caps are per period (month, quarter or calendar year) and are counted by replaying the
   card's earlier purchases through the same algorithm, so a cap is never double counted.
3. Points are turned into dollars at the card's own cents-per-point.
4. A term that could not be verified is left out unless the caller opts in, and the result
   says so; a purchase the engine cannot price returns ``computable=False`` instead of a guess.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from rewards_advisor.rules.models import (
    Cap,
    Card,
    Excluded,
    Period,
    Portion,
    Purchase,
    Ranking,
    RewardResult,
    Rule,
    Status,
    Warning_,
)
from rewards_advisor.rules.taxonomy import covers

CENT = Decimal("0.01")
ZERO = Decimal(0)


@dataclass(frozen=True)
class Options:
    """What the caller is willing to assume.

    ``include_unverified``: apply terms that could not be verified (flagged in the result).
    ``held_cards``: ids of cards the user already holds; a card closed to new applicants is
    only ranked when the user holds it.
    ``include_rotating``: apply rotating-category rules (the wallet optimiser turns this off:
    it plans a whole year and needs a known calendar for every quarter).
    ``selections``: the holder's chosen categories for rules that need a choice, keyed
    ``"<card_id>:<rule_id>"``; without an entry the engine assumes this purchase's category
    is the chosen one, and says so.
    """

    include_unverified: bool = False
    selections: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    held_cards: frozenset[str] = frozenset()
    include_rotating: bool = True


DEFAULT = Options()


def quarter_of(day: date) -> str:
    return f"{day.year}Q{(day.month - 1) // 3 + 1}"


def _bucket(period: Period, day: date) -> str:
    if period is Period.MONTH:
        return f"{day.year}-{day.month:02d}"
    if period is Period.QUARTER:
        return quarter_of(day)
    return str(day.year)


@dataclass
class _Earn:
    portions: list[Portion] = field(default_factory=list)
    warnings: list[Warning_] = field(default_factory=list)
    excluded_unverified: list[str] = field(default_factory=list)
    computable: bool = True


def _cap_of(card: Card, rule: Rule) -> tuple[str, Cap] | None:
    if rule.cap is not None:
        return rule.id, rule.cap
    if rule.cap_group is not None:
        return rule.cap_group, card.cap_groups[rule.cap_group]
    return None


def _validate_selections(card: Card, opts: Options) -> None:
    """Refuse a selection that names no such rule, too many categories or foreign ones."""
    rules = {r.id: r for r in card.rules}
    for key, chosen in opts.selections.items():
        card_id, _, rule_id = key.partition(":")
        if card_id != card.id:
            continue
        rule = rules.get(rule_id)
        if rule is None or rule.selection is None:
            raise ValueError(f"{key}: no such rule that takes a selection")
        if len(chosen) > rule.choose_count:
            raise ValueError(f"{key}: {len(chosen)} categories chosen, at most {rule.choose_count}")
        unknown = [c for c in chosen if c not in rule.categories]
        if unknown:
            raise ValueError(f"{key}: {unknown} are not categories of this rule")


def _selection_ok(card: Card, rule: Rule, purchase: Purchase, opts: Options) -> bool | None:
    """True/False when a selection decides it; None when none was given (assume chosen)."""
    chosen = opts.selections.get(f"{card.id}:{rule.id}")
    if chosen is None:
        return None
    return any(covers(c, purchase.category) for c in chosen)


def _matches(rule: Rule, purchase: Purchase) -> bool:
    """Everything except status, channel, merchant and selection (those carry warnings)."""
    if not any(covers(c, purchase.category) for c in rule.categories):
        return False
    if any(covers(c, purchase.category) for c in rule.exclude_categories):
        return False
    return rule.quarter is None or rule.quarter == quarter_of(purchase.on)


@dataclass(frozen=True)
class Eligibility:
    """The rules that apply to a purchase, and what kept the others out (for the warnings)."""

    rules: tuple[Rule, ...]
    channel_gap: frozenset[str]  # a channel-specific rate skipped because the channel is unknown
    merchant_gap: bool  # a merchant-specific rate skipped because no merchant was given
    excluded_unverified: tuple[str, ...]


def eligible_rules(card: Card, purchase: Purchase, opts: Options = DEFAULT) -> Eligibility:
    """Which of ``card``'s rules apply to ``purchase``. The one place that decides it: the
    engine earns with these, and the wallet optimiser builds its model from them."""
    rules: list[Rule] = []
    channel_gap: set[str] = set()
    merchant_gap = False
    excluded: list[str] = []
    for rule in card.rules:
        if not _matches(rule, purchase):
            continue
        if rule.quarter is not None and not opts.include_rotating:
            continue
        if rule.channel is not None and purchase.channel != rule.channel:
            if purchase.channel is None:
                channel_gap.add(rule.channel)
            continue
        if rule.merchants is not None and purchase.merchant not in rule.merchants:
            if purchase.merchant is None:
                merchant_gap = True
            continue
        if purchase.merchant in rule.exclude_merchants:
            continue
        if rule.status is Status.UNVERIFIED and not opts.include_unverified:
            excluded.append(rule.id)
            continue
        if rule.selection is not None and _selection_ok(card, rule, purchase, opts) is False:
            continue
        rules.append(rule)
    return Eligibility(tuple(rules), frozenset(channel_gap), merchant_gap, tuple(excluded))


def _earn_purchase(
    card: Card,
    purchase: Purchase,
    usage: dict[tuple[str, str], Decimal],
    opts: Options,
    *,
    report: bool,
) -> _Earn:
    earn = _Earn()
    remaining = purchase.amount
    found = eligible_rules(card, purchase, opts)
    candidates = list(found.rules)
    channel_gap, merchant_gap = found.channel_gap, found.merchant_gap
    earn.excluded_unverified.extend(found.excluded_unverified)
    candidates.sort(key=lambda r: -r.rate)  # stable: card order breaks ties

    for rule in candidates:
        if remaining <= 0:
            break
        cap = _cap_of(card, rule)
        if cap is None:
            take = remaining
        else:
            key = (cap[0], _bucket(cap[1].period, purchase.on))
            take = min(remaining, max(ZERO, cap[1].amount - usage.get(key, ZERO)))
            usage[key] = usage.get(key, ZERO) + take
        if take > 0:
            earn.portions.append(_portion(card, take, rule.rate, rule.id))
            remaining -= take
            if report:
                _applied_warnings(card, rule, purchase, opts, earn)
    if remaining > 0:
        if card.base.status is Status.UNVERIFIED and not opts.include_unverified:
            earn.computable = False
            earn.excluded_unverified.append("base_rate")
        else:
            earn.portions.append(_portion(card, remaining, card.base.rate, "base"))
            if report and card.base.status is Status.UNVERIFIED:
                earn.warnings.append(
                    Warning_(
                        code="unverified_applied",
                        message="base: applied although it could not be verified",
                    )
                )
    if report:
        _purchase_warnings(card, purchase, opts, earn, channel_gap, merchant_gap)
    return earn


def _portion(card: Card, amount: Decimal, rate: Decimal, rule_id: str) -> Portion:
    units = amount * rate
    cents = card.point_value.cents if card.point_value else Decimal(100)
    usd = units * cents / Decimal(100) if card.reward_unit == "points" else units
    return Portion(amount=amount, rate=rate, rule_id=rule_id, units=units, usd=usd)


def _applied_warnings(
    card: Card, rule: Rule, purchase: Purchase, opts: Options, earn: _Earn
) -> None:
    def add(code: str, message: str) -> None:
        if all(w.code != code for w in earn.warnings):
            earn.warnings.append(Warning_(code=code, message=message))

    if rule.requires_activation:
        add(
            "activation",
            f"{rule.id}: assumes the {rule.quarter or 'bonus'} categories are activated",
        )
    if rule.selection is not None and f"{card.id}:{rule.id}" not in opts.selections:
        add(
            "selection_assumed",
            f"{rule.id}: assumes {purchase.category} is the card's selected bonus category",
        )
    if rule.status is Status.UNVERIFIED:
        add("unverified_applied", f"{rule.id}: applied although it could not be verified")


def _purchase_warnings(
    card: Card,
    purchase: Purchase,
    opts: Options,
    earn: _Earn,
    channel_gap: frozenset[str],
    merchant_gap: bool,
) -> None:
    def add(code: str, message: str) -> None:
        earn.warnings.append(Warning_(code=code, message=message))

    if channel_gap:
        add("channel_unknown", f"a {'/'.join(sorted(channel_gap))} rate was not applied: "
            "how the purchase was made is not known")  # fmt: skip
    if merchant_gap:
        add("merchant_unknown", "a merchant-specific rate was not applied: no merchant given")
    rotating = [r for r in card.rules if r.quarter is not None]
    if rotating and all(r.quarter != quarter_of(purchase.on) for r in rotating):
        add(
            "rotating_calendar_missing",
            f"no rotating categories on record for {quarter_of(purchase.on)}; "
            "only fixed rates used",
        )
    if card.membership_required:
        add("membership", f"requires an active {card.membership_required} membership")
    if not card.open_to_new_applicants:
        add("closed_to_new", "closed to new applicants; applies to existing cardholders")
    if card.point_value is not None:
        add(
            "points_valued",
            f"points valued at {card.point_value.cents} cents each "
            f"({card.point_value.status.value})",
        )
    if earn.excluded_unverified and not opts.include_unverified:
        add(
            "unverified_excluded",
            f"left out, could not be verified: {sorted(set(earn.excluded_unverified))}",
        )
    if card.annual_fee.status is Status.UNVERIFIED:
        add("fee_unverified", "the annual fee could not be verified")


def _replay(
    card: Card, purchases: Sequence[Purchase], opts: Options, *, report_last_only: bool
) -> list[_Earn]:
    """Earn every purchase in date order; cap usage carries from one to the next."""
    _validate_selections(card, opts)
    order = sorted(range(len(purchases)), key=lambda i: purchases[i].on)
    usage: dict[tuple[str, str], Decimal] = {}
    out: dict[int, _Earn] = {}
    last = len(purchases) - 1
    for i in order:
        report = (i == last) if report_last_only else True
        out[i] = _earn_purchase(card, purchases[i], usage, opts, report=report)
    return [out[i] for i in range(len(purchases))]


def _result(card: Card, purchase: Purchase, earn: _Earn) -> RewardResult:
    if earn.computable:
        units = sum((p.units for p in earn.portions), ZERO)
        usd: Decimal | None = sum((p.usd for p in earn.portions), ZERO).quantize(
            CENT, rounding=ROUND_HALF_UP
        )
    else:
        units, usd = None, None
    return RewardResult(
        card_id=card.id,
        card_name=card.name,
        amount=purchase.amount,
        computable=earn.computable,
        usd=usd,
        units=units,
        reward_unit=card.reward_unit,
        portions=tuple(earn.portions) if earn.computable else (),
        warnings=tuple(earn.warnings),
        excluded_unverified=tuple(sorted(set(earn.excluded_unverified))),
        annual_fee=card.annual_fee.amount,
        checked_on=card.checked_on,
    )


def reward_for(
    card: Card,
    purchase: Purchase,
    history: Sequence[Purchase] = (),
    opts: Options = DEFAULT,
) -> RewardResult:
    """The reward for ``purchase`` on ``card``, after the card's earlier ``history``.

    ``history`` is what was already spent on this card (any order); only purchases in the
    same cap period as ``purchase`` affect it.
    """
    purchases = [*history, purchase]
    earns = _replay(card, purchases, opts, report_last_only=True)
    return _result(card, purchase, earns[-1])


def best_card(
    purchase: Purchase,
    cards: Iterable[Card],
    history: Mapping[str, Sequence[Purchase]] | None = None,
    opts: Options = DEFAULT,
) -> Ranking:
    """Every card ranked for one purchase: most dollars first, then the lower annual fee, then id.

    Cards that cannot be priced come last. A card closed to new applicants is left out (and
    listed in ``Ranking.excluded``) unless its id is in ``opts.held_cards``. The annual fee is a
    tie-break only; use ``annual_net`` to weigh fees against a year of spending.
    """
    hist = history or {}
    ranked: list[Card] = []
    excluded: list[Excluded] = []
    for card in cards:
        if card.open_to_new_applicants or card.id in opts.held_cards:
            ranked.append(card)
        else:
            excluded.append(
                Excluded(card_id=card.id, reason="closed to new applicants and not held")
            )
    results = [reward_for(c, purchase, hist.get(c.id, ()), opts) for c in ranked]
    results.sort(
        key=lambda r: (
            not r.computable,
            -(r.usd if r.usd is not None else ZERO),
            r.annual_fee,
            r.card_id,
        )
    )
    return Ranking(purchase=purchase, results=tuple(results), excluded=tuple(excluded))


@dataclass(frozen=True)
class AnnualResult:
    card_id: str
    gross_usd: Decimal | None
    annual_fee: Decimal
    net_usd: Decimal | None
    warnings: tuple[Warning_, ...]


def annual_net(card: Card, purchases: Sequence[Purchase], opts: Options = DEFAULT) -> AnnualResult:
    """A year of ``purchases`` on one card, net of its annual fee (credits are not counted)."""
    earns = _replay(card, purchases, opts, report_last_only=False)
    if any(not e.computable for e in earns):
        return AnnualResult(card.id, None, card.annual_fee.amount, None, ())
    gross = sum((p.usd for e in earns for p in e.portions), ZERO).quantize(
        CENT, rounding=ROUND_HALF_UP
    )
    warnings: dict[str, Warning_] = {}
    for e in earns:
        for w in e.warnings:
            warnings.setdefault(w.code, w)
    return AnnualResult(
        card.id, gross, card.annual_fee.amount, gross - card.annual_fee.amount,
        tuple(warnings.values()),
    )  # fmt: skip


def annual_portions(
    card: Card, purchases: Sequence[Purchase], opts: Options = DEFAULT
) -> tuple[Decimal | None, list[tuple[Purchase, Portion]]]:
    """A year of ``purchases`` replayed on one card: the gross dollars (None if the card cannot
    be priced) and every portion each purchase earned, as the engine allocated it."""
    earns = _replay(card, purchases, opts, report_last_only=False)
    if any(not e.computable for e in earns):
        return None, []
    portions = [(purchases[i], p) for i, e in enumerate(earns) for p in e.portions]
    gross = sum((p.usd for _, p in portions), ZERO).quantize(CENT, rounding=ROUND_HALF_UP)
    return gross, portions
