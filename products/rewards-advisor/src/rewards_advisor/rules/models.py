"""The data model: cards, their reward rules and where every term came from.

Money and rates are ``Decimal``, never ``float``. In a card file a rate is *units per
dollar*: ``0.02`` is 2% cash back on a cash card, ``3`` is 3 points per dollar on a points
card. Every term carries a ``status`` (``verified`` against the issuer's own page on
``checked_on``, ``unverified`` when it could not be confirmed, or ``policy`` for a
valuation choice we made on purpose) so nothing is guessed silently.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

from rewards_advisor.rules.taxonomy import ANY, CATEGORIES


class Status(StrEnum):
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    POLICY = "policy"  # a deliberate choice (points valuation), documented in the note


class Period(StrEnum):
    MONTH = "month"  # a calendar month (billing cycles are approximated by months)
    QUARTER = "quarter"  # a calendar quarter
    YEAR = "year"  # a calendar year; some issuers use the cardmember year (see the note)


Channel = Literal["portal", "direct", "online", "in_store", "apple_pay"]
Selection = Literal["choose", "auto_top"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Cap(_Frozen):
    """At most ``amount`` dollars of purchases earn the rate in each ``period``."""

    amount: Decimal = Field(gt=0)
    period: Period


class Fee(_Frozen):
    amount: Decimal = Field(ge=0)
    status: Status
    note: str = ""


class BaseRate(_Frozen):
    rate: Decimal = Field(ge=0)
    status: Status


class PointValue(_Frozen):
    """What one point or mile is worth, in cents. Default policy: 1 cent (conservative)."""

    cents: Decimal = Field(gt=0)
    status: Status
    source_url: HttpUrl
    checked_on: date
    note: str = ""


class Rule(_Frozen):
    """One bonus rate. The best eligible rate with room under its cap earns first."""

    id: str
    categories: tuple[str, ...] = Field(min_length=1)
    rate: Decimal = Field(gt=0)
    status: Status
    channel: Channel | None = None  # the purchase must be made this way
    merchants: tuple[str, ...] | None = None  # the purchase must be at one of these
    exclude_merchants: tuple[str, ...] = ()
    exclude_categories: tuple[str, ...] = ()  # the rate does not apply to these
    cap: Cap | None = None
    cap_group: str | None = None  # share a card-level cap with other rules
    quarter: str | None = None  # "2026Q4": a rotating category, active that quarter only
    requires_activation: bool = False
    selection: Selection | None = None
    choose_count: int = Field(default=1, ge=1)
    note: str = ""

    @model_validator(mode="after")
    def _check(self) -> Rule:
        unknown = [
            c
            for c in (*self.categories, *self.exclude_categories)
            if c != ANY and c not in CATEGORIES
        ]
        if unknown:
            raise ValueError(f"rule {self.id}: unknown categories {unknown}")
        if self.cap is not None and self.cap_group is not None:
            raise ValueError(f"rule {self.id}: a rule has its own cap or a group, not both")
        if self.quarter is not None and not (
            len(self.quarter) == 6 and self.quarter[:4].isdigit() and self.quarter[4:] in {
                "Q1", "Q2", "Q3", "Q4"
            }
        ):  # fmt: skip
            raise ValueError(f"rule {self.id}: quarter must look like 2026Q4")
        return self


class Card(_Frozen):
    id: str
    name: str
    issuer: str
    source_url: HttpUrl  # the issuer's public page the terms were read from
    extra_sources: tuple[HttpUrl, ...] = ()
    checked_on: date
    open_to_new_applicants: bool = True
    membership_required: str | None = None  # e.g. "costco", "amazon_prime"
    reward_unit: Literal["cash", "points"]
    point_value: PointValue | None = None
    annual_fee: Fee
    base: BaseRate
    cap_groups: dict[str, Cap] = Field(default_factory=dict)
    rules: tuple[Rule, ...] = ()
    excluded_by_design: tuple[str, ...] = ()  # terms we do not model (sign-up bonus, credits)
    note: str = ""

    @model_validator(mode="after")
    def _check(self) -> Card:
        if (self.reward_unit == "points") != (self.point_value is not None):
            raise ValueError(f"{self.id}: a points card has a point_value, a cash card has none")
        ids = [r.id for r in self.rules]
        if len(ids) != len(set(ids)):
            raise ValueError(f"{self.id}: duplicate rule ids")
        for rule in self.rules:
            if rule.cap_group is not None and rule.cap_group not in self.cap_groups:
                raise ValueError(f"{self.id}: rule {rule.id} uses an undefined cap group")
        return self

    def unverified_terms(self) -> list[str]:
        """Ids of the terms that could not be verified (the fee and base rate by name)."""
        out = [r.id for r in self.rules if r.status is Status.UNVERIFIED]
        if self.annual_fee.status is Status.UNVERIFIED:
            out.append("annual_fee")
        if self.base.status is Status.UNVERIFIED:
            out.append("base_rate")
        return out


class Purchase(_Frozen):
    amount: Decimal = Field(gt=0)
    category: str
    on: date
    merchant: str | None = None
    channel: Channel | None = None

    @model_validator(mode="after")
    def _check(self) -> Purchase:
        if self.category not in CATEGORIES:
            raise ValueError(f"unknown category {self.category!r}")
        return self


class Warning_(_Frozen):
    """Something the caller must say alongside the number (an assumption or a gap)."""

    code: str
    message: str


class Portion(_Frozen):
    amount: Decimal  # dollars of the purchase that earned ``rate``
    rate: Decimal
    rule_id: str  # a rule id, or "base"
    units: Decimal
    usd: Decimal


class RewardResult(_Frozen):
    """The reward for one purchase on one card. ``usd`` is None when it cannot be computed."""

    card_id: str
    card_name: str
    amount: Decimal
    computable: bool
    usd: Decimal | None
    units: Decimal | None
    reward_unit: Literal["cash", "points"]
    portions: tuple[Portion, ...] = ()
    warnings: tuple[Warning_, ...] = ()
    excluded_unverified: tuple[str, ...] = ()
    annual_fee: Decimal
    checked_on: date


class Ranking(_Frozen):
    purchase: Purchase
    results: tuple[RewardResult, ...]  # best first; cards that cannot be computed last

    @property
    def best(self) -> RewardResult | None:
        return self.results[0] if self.results and self.results[0].computable else None
