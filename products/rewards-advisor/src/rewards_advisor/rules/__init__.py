"""The rewards rules engine (Rewards Advisor phase 1): the one place reward numbers come from."""

from rewards_advisor.rules.catalog import get_card, load_cards
from rewards_advisor.rules.engine import (
    AnnualResult,
    Options,
    annual_net,
    annual_portions,
    best_card,
    reward_for,
)
from rewards_advisor.rules.models import Card, Purchase, Ranking, RewardResult
from rewards_advisor.rules.taxonomy import CATEGORIES, normalize_category

__all__ = [
    "CATEGORIES",
    "AnnualResult",
    "Card",
    "Options",
    "Purchase",
    "Ranking",
    "RewardResult",
    "annual_net",
    "annual_portions",
    "best_card",
    "get_card",
    "load_cards",
    "normalize_category",
    "reward_for",
]
