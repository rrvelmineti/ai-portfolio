"""Load the card files shipped in ``rewards_advisor/data/cards``."""

from __future__ import annotations

import json
from functools import lru_cache
from importlib import resources
from pathlib import Path

from rewards_advisor.rules.models import Card


def cards_dir() -> Path:
    return Path(str(resources.files("rewards_advisor").joinpath("data/cards")))


@lru_cache(maxsize=1)
def load_cards(directory: Path | None = None) -> tuple[Card, ...]:
    """Every card, sorted by id. A file that does not validate raises, so CI catches it."""
    folder = directory or cards_dir()
    cards = [
        Card.model_validate(json.loads(p.read_text("utf-8"))) for p in sorted(folder.glob("*.json"))
    ]
    ids = [c.id for c in cards]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate card ids")
    return tuple(sorted(cards, key=lambda c: c.id))


def get_card(card_id: str) -> Card:
    for card in load_cards():
        if card.id == card_id:
            return card
    raise KeyError(card_id)
