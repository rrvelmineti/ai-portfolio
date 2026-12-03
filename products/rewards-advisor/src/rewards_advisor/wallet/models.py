"""Wallet optimiser inputs and outputs. Money is ``Decimal``; every number in a result is the
rules engine's, not the solver's (see ``solve.py``)."""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rewards_advisor.rules.models import Channel
from rewards_advisor.rules.taxonomy import CATEGORIES

#: said in every result (the API response and wallet-results.md carry it verbatim)
ASSUMPTIONS: tuple[str, ...] = (
    "Spending is assumed to be even across the year, so a monthly cap is scaled to 12 months and a "
    "quarterly cap to 4. This is exact only for even spending; uneven months can earn less.",
    "Rotating categories and terms that could not be verified are left out unless asked for.",
    "Points are valued at each card's cents-per-point (1 cent unless its card file says so).",
    "Sign-up bonuses, first-year offers and statement credits are not counted; annual fees are.",
    "A card closed to new applicants is only considered if you say you already hold it.",
)

MAX_LINES = 40
MAX_CARDS = 5
MAX_ANNUAL = Decimal(10_000_000)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SpendLine(_Frozen):
    """Dollars spent in a year on one category, optionally through a channel or at a merchant."""

    category: str
    annual: Decimal = Field(ge=0, le=MAX_ANNUAL)
    channel: Channel | None = None
    merchant: str | None = Field(default=None, max_length=60)

    @model_validator(mode="after")
    def _check(self) -> SpendLine:
        if self.category not in CATEGORIES:
            raise ValueError(f"unknown category {self.category!r}")
        return self


class WalletRequest(_Frozen):
    spend: tuple[SpendLine, ...] = Field(min_length=1, max_length=MAX_LINES)
    max_cards: int = Field(default=3, ge=1, le=MAX_CARDS)
    hassle_cost: Decimal = Field(default=Decimal(0), ge=0, le=1000)  # dollars a year per card
    allowed_cards: tuple[str, ...] | None = None
    required_cards: tuple[str, ...] = ()
    held_cards: tuple[str, ...] = ()
    include_unverified: bool = False
    selections: dict[str, tuple[str, ...]] = Field(default_factory=dict)  # "<card>:<rule>"


class WalletCard(_Frozen):
    card_id: str
    name: str
    annual_fee: Decimal
    selections: dict[str, tuple[str, ...]] = Field(default_factory=dict)  # rule id -> categories


class WalletAllocation(_Frozen):
    category: str
    card_id: str
    rule_id: str  # a rule id, or "base"
    amount: Decimal  # dollars a year that earn ``rate``
    rate: Decimal  # reward units per dollar (0.03 is 3% cash, 3 is 3 points)
    usd: Decimal


class Excluded(_Frozen):
    card_id: str
    reason: str


class WalletResult(_Frozen):
    cards: tuple[WalletCard, ...]
    allocations: tuple[WalletAllocation, ...]
    gross_usd: Decimal
    annual_fees: Decimal
    hassle_cost: Decimal
    net_usd: Decimal  # gross minus fees (the figure the old app called net rewards)
    objective_usd: Decimal  # net minus the hassle cost: what the optimiser maximised
    baseline_usd: Decimal  # one flat card (Citi Double Cash's base rate) on the same spending
    gain_vs_baseline_usd: Decimal
    excluded: tuple[Excluded, ...] = ()
    warnings: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ASSUMPTIONS


class CurvePoint(_Frozen):
    n_cards: int
    result: WalletResult
    gain_from_previous_usd: Decimal  # vs one fewer card (vs the baseline for the first)


class WalletError(ValueError):
    """The request cannot be optimised (unknown card, no candidates, solver failure)."""
