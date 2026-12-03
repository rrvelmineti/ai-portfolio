"""The wallet optimiser: which cards to carry, and which card for each kind of spending.

One source of truth: the solver only *searches*. Its model is built from the engine's own
eligibility and caps (``rules.segments``), and the wallet it picks is then **replayed through the
rules engine** (``annual_portions``); every dollar in a result is the engine's. If the engine's
total and the solver's objective differ by more than a few cents, the result says so.

The model is the old app's mixed-integer program (SciPy's HiGHS): hold a card or not, how much of
each line of spending goes to each earning segment of each card, and which category a
choose-one rule is set to. SciPy is imported inside ``_solve`` so the API starts without it.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from rewards_advisor.rules import Card, Options, Purchase, annual_portions, load_cards
from rewards_advisor.rules.segments import Segment, earning_segments
from rewards_advisor.wallet.models import (
    CurvePoint,
    Excluded,
    SpendLine,
    WalletAllocation,
    WalletCard,
    WalletError,
    WalletRequest,
    WalletResult,
)

log = logging.getLogger("rewards_advisor.wallet")

CENT = Decimal("0.01")
YEAR = 2026  # only the months matter: caps are per month, quarter or calendar year
TOLERANCE = Decimal("0.05")  # solver vs engine, in dollars
TIME_LIMIT_S = 15.0
BASELINE_CARD = "citi_double_cash"


@dataclass
class _Model:
    """Variable and row bookkeeping for one solve."""

    cards: list[Card]
    lines: list[SpendLine]
    segs: dict[tuple[int, int], list[Segment]]  # (card index, line index) -> segments
    y: dict[int, int]  # card index -> variable
    x: dict[tuple[int, int, int], int]  # (card, line, segment) -> variable
    z: dict[tuple[int, str, str], int]  # (card, rule id, category) -> variable
    n: int


def _probe(line: SpendLine) -> Purchase:
    return Purchase(
        amount=Decimal(1),
        category=line.category,
        on=dt.date(YEAR, 6, 15),
        channel=line.channel,
        merchant=line.merchant,
    )


def _engine_options(
    req: WalletRequest, selections: dict[str, tuple[str, ...]] | None = None
) -> Options:
    return Options(
        include_unverified=req.include_unverified,
        selections=selections if selections is not None else dict(req.selections),
        held_cards=frozenset(req.held_cards),
        include_rotating=False,
    )


def _candidates(req: WalletRequest) -> tuple[list[Card], list[Excluded]]:
    by_id = {c.id: c for c in load_cards()}
    wanted = list(req.allowed_cards) if req.allowed_cards is not None else sorted(by_id)
    unknown = [i for i in [*wanted, *req.required_cards, *req.held_cards] if i not in by_id]
    if unknown:
        raise WalletError(f"unknown cards: {sorted(set(unknown))}")
    if set(req.required_cards) - set(wanted):
        raise WalletError("a required card is not among the allowed cards")
    cards: list[Card] = []
    excluded: list[Excluded] = []
    opts = _engine_options(req)
    probe = _probe(req.spend[0])
    for card_id in sorted(set(wanted)):
        card = by_id[card_id]
        if not card.open_to_new_applicants and card_id not in req.held_cards:
            excluded.append(
                Excluded(card_id=card_id, reason="closed to new applicants and not held")
            )
        elif earning_segments(card, probe, opts) is None:
            excluded.append(Excluded(card_id=card_id, reason="its base rate could not be verified"))
        else:
            cards.append(card)
    closed_required = [c for c in req.required_cards if c in {e.card_id for e in excluded}]
    if closed_required:
        raise WalletError(f"required cards that cannot be used: {closed_required}")
    if not cards:
        raise WalletError("no cards available to choose from")
    return cards, excluded


def _build(req: WalletRequest, cards: list[Card]) -> _Model:
    lines = [ln for ln in req.spend if ln.annual > 0]
    if not lines:
        raise WalletError("no spending to optimise")
    opts = _engine_options(req)
    m = _Model(cards, lines, {}, {}, {}, {}, 0)
    for ci, card in enumerate(cards):
        m.y[ci] = m.n
        m.n += 1
        for li, line in enumerate(lines):
            segs = earning_segments(card, _probe(line), opts)
            assert segs is not None  # candidates are priceable  # noqa: S101
            m.segs[ci, li] = segs
            for si, seg in enumerate(segs):
                m.x[ci, li, si] = m.n
                m.n += 1
                if seg.selection_category is not None:
                    rule_key = (ci, seg.rule_id)
                    for rule in card.rules:
                        if rule.id == seg.rule_id:
                            for cat in rule.categories:
                                m.z.setdefault((rule_key[0], rule_key[1], cat), -1)
    for key in sorted(m.z):
        m.z[key] = m.n
        m.n += 1
    return m


def _solve(req: WalletRequest, m: _Model) -> list[float]:
    """Build and solve the program. SciPy is imported here, not at module load."""
    import numpy as np  # noqa: PLC0415
    from scipy.optimize import Bounds, LinearConstraint, milp  # noqa: PLC0415
    from scipy.sparse import coo_matrix  # noqa: PLC0415

    rows: list[dict[int, float]] = []
    lo: list[float] = []
    hi: list[float] = []

    def row(coefs: dict[int, float], low: float, high: float) -> None:
        rows.append(coefs)
        lo.append(low)
        hi.append(high)

    inf = float("inf")
    for li, line in enumerate(m.lines):  # every dollar of a line goes somewhere
        spend = float(line.annual)
        row({v: 1.0 for (c, ll, _s), v in m.x.items() if ll == li}, spend, spend)
    for ci in range(len(m.cards)):  # only cards held earn
        for li, line in enumerate(m.lines):
            coefs = {v: 1.0 for (c, ll, _s), v in m.x.items() if c == ci and ll == li}
            coefs[m.y[ci]] = -float(line.annual)
            row(coefs, -inf, 0.0)
    caps: dict[tuple[int, str], tuple[float, dict[int, float]]] = {}
    for (ci, li, si), var in m.x.items():
        seg = m.segs[ci, li][si]
        if seg.cap_key is not None and seg.cap_annual is not None:
            entry = caps.setdefault((ci, seg.cap_key), (float(seg.cap_annual), {}))
            entry[1][var] = 1.0
    for cap, coefs in caps.values():
        row(coefs, -inf, cap)
    choice_rules = {(c, r) for (c, r, _cat) in m.z}
    for ci, rule_id in sorted(
        choice_rules
    ):  # a choose-one rule picks at most choose_count categories
        rule = next(r for r in m.cards[ci].rules if r.id == rule_id)
        row(
            {v: 1.0 for (c, r, _k), v in m.z.items() if (c, r) == (ci, rule_id)},
            -inf,
            float(rule.choose_count),
        )
    for (ci, li, si), var in m.x.items():
        seg = m.segs[ci, li][si]
        if seg.selection_category is not None:
            zvar = m.z[ci, seg.rule_id, seg.selection_category]
            row({var: 1.0, zvar: -float(m.lines[li].annual)}, -inf, 0.0)
    row({v: 1.0 for v in m.y.values()}, 0.0, float(req.max_cards))

    cost = np.zeros(m.n)
    lower = np.zeros(m.n)
    upper = np.full(m.n, inf)
    integrality = np.zeros(m.n)
    for (ci, li, si), var in m.x.items():
        cost[var] = -float(m.segs[ci, li][si].usd_per_dollar)
    for (
        ci,
        var,
    ) in m.y.items():  # a tiny per-card cost breaks exact ties: fewer cards, then id order
        cost[var] = float(m.cards[ci].annual_fee.amount + req.hassle_cost) + 1e-4 * (1 + ci / 100)
        upper[var] = 1.0
        integrality[var] = 1
        if m.cards[ci].id in req.required_cards:
            lower[var] = 1.0
    for (ci, rule_id, cat), var in m.z.items():
        upper[var] = 1.0
        integrality[var] = 1
        fixed = req.selections.get(f"{m.cards[ci].id}:{rule_id}")
        if fixed is not None and cat not in fixed:
            upper[var] = 0.0

    a = coo_matrix(
        (
            [v for r in rows for v in r.values()],
            ([i for i, r in enumerate(rows) for _ in r], [c for r in rows for c in r]),
        ),
        shape=(len(rows), m.n),
    ).tocsr()
    res = milp(
        c=cost,
        constraints=LinearConstraint(a, np.array(lo), np.array(hi)),
        integrality=integrality,
        bounds=Bounds(lower, upper),
        options={"mip_rel_gap": 0.0, "time_limit": TIME_LIMIT_S},
    )
    if not res.success:
        raise WalletError(f"the optimiser could not solve this request: {res.message}")
    return [float(v) for v in res.x]


def _cents(value: float) -> Decimal:
    return Decimal(str(round(value, 2)))


def _replay(req: WalletRequest, m: _Model, x: list[float]) -> WalletResult:
    held = [ci for ci, var in m.y.items() if x[var] > 0.5]
    selections: dict[str, tuple[str, ...]] = {}
    for (ci, rule_id, cat), var in m.z.items():
        if ci in held and x[var] > 0.5:
            key = f"{m.cards[ci].id}:{rule_id}"
            selections[key] = (*selections.get(key, ()), cat)
    # per card and line, the dollars the solver assigned (cents, with the remainder on the largest)
    amounts: dict[tuple[int, int], Decimal] = {}
    for li, line in enumerate(m.lines):
        share = {
            ci: sum(x[v] for (c, ll, _s), v in m.x.items() if c == ci and ll == li) for ci in held
        }
        cents = {ci: _cents(a) for ci, a in share.items()}
        if cents:
            biggest = max(cents, key=lambda c: cents[c])
            cents[biggest] += line.annual - sum(cents.values(), Decimal(0))
        amounts.update({(ci, li): amt for ci, amt in cents.items() if amt > 0})
    opts = _engine_options(req, selections)
    allocations: dict[tuple[str, str, str, Decimal], list[Decimal]] = {}
    gross = Decimal(0)
    wallet_cards: list[WalletCard] = []
    warnings: list[str] = []
    for ci in sorted(held, key=lambda i: m.cards[i].id):
        card = m.cards[ci]
        order = sorted(
            (li for (c, li) in amounts if c == ci),
            key=lambda li: -max(s.usd_per_dollar for s in m.segs[ci, li]),
        )  # spend the best-earning lines first each month, as the optimum assumes
        purchases = [
            Purchase(
                amount=amounts[ci, li] / 12,
                category=m.lines[li].category,
                on=dt.date(YEAR, month, 15),
                channel=m.lines[li].channel,
                merchant=m.lines[li].merchant,
            )
            for month in range(1, 13)
            for li in order
        ]
        total, portions = annual_portions(card, purchases, opts)
        if total is None:
            raise WalletError(f"{card.id} could not be priced")  # excluded earlier; defensive
        gross += total
        for purchase, p in portions:
            slot = allocations.setdefault(
                (card.id, purchase.category, p.rule_id, p.rate), [Decimal(0), Decimal(0)]
            )
            slot[0] += p.amount
            slot[1] += p.usd
        wallet_cards.append(
            WalletCard(
                card_id=card.id,
                name=card.name,
                annual_fee=card.annual_fee.amount,
                selections={
                    k.split(":", 1)[1]: v
                    for k, v in selections.items()
                    if k.startswith(card.id + ":")
                },
            )
        )
    fees = sum((c.annual_fee for c in wallet_cards), Decimal(0))
    hassle = req.hassle_cost * len(wallet_cards)
    total_spend = sum((ln.annual for ln in m.lines), Decimal(0))
    base_card = next((c for c in load_cards() if c.id == BASELINE_CARD), None)
    baseline = (
        (total_spend * base_card.base.rate - base_card.annual_fee.amount).quantize(
            CENT, rounding=ROUND_HALF_UP
        )
        if base_card
        else Decimal(0)
    )
    solver_gross = sum(
        Decimal(str(x[var])) * m.segs[ci, li][si].usd_per_dollar
        for (ci, li, si), var in m.x.items()
    )
    if abs(solver_gross - gross) > TOLERANCE:
        warnings.append(
            f"the optimiser's estimate (${solver_gross:.2f}) and the rules engine's total "
            f"(${gross:.2f}) differ; the engine's figure is shown"
        )
        log.warning(
            "wallet.solver_engine_gap", extra={"fields": {"gap": str(solver_gross - gross)}}
        )
    net = gross - fees
    return WalletResult(
        cards=tuple(wallet_cards),
        allocations=tuple(
            WalletAllocation(
                category=cat,
                card_id=cid,
                rule_id=rule,
                amount=amt.quantize(CENT, rounding=ROUND_HALF_UP),
                rate=rate,
                usd=usd.quantize(CENT, rounding=ROUND_HALF_UP),
            )
            for (cid, cat, rule, rate), (amt, usd) in sorted(allocations.items())
        ),
        gross_usd=gross,
        annual_fees=fees,
        hassle_cost=hassle,
        net_usd=net,
        objective_usd=net - hassle,
        baseline_usd=baseline,
        gain_vs_baseline_usd=net - baseline,
        warnings=tuple(warnings),
    )


def optimize_wallet(req: WalletRequest) -> WalletResult:
    """The best wallet of at most ``req.max_cards`` cards for ``req.spend``."""
    cards, excluded = _candidates(req)
    model = _build(req, cards)
    result = _replay(req, model, _solve(req, model))
    return result.model_copy(update={"excluded": tuple(excluded)})


def wallet_curve(req: WalletRequest, up_to: int = 4) -> list[CurvePoint]:
    """The best wallet for each size 1..up_to: where extra cards stop paying."""
    points: list[CurvePoint] = []
    previous: Decimal | None = None
    for n in range(1, up_to + 1):
        result = optimize_wallet(req.model_copy(update={"max_cards": n}))
        floor = previous if previous is not None else result.baseline_usd
        points.append(
            CurvePoint(n_cards=n, result=result, gain_from_previous_usd=result.net_usd - floor)
        )
        previous = result.net_usd
    return points


def lines_from(spend: Mapping[str, float | Decimal]) -> tuple[SpendLine, ...]:
    """Convenience: ``{category: annual dollars}`` to spending lines."""
    return tuple(SpendLine(category=c, annual=Decimal(str(a))) for c, a in spend.items())
