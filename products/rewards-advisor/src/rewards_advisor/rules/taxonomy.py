"""The spending categories the rules engine understands, and how free text maps onto them.

A rule on a parent category covers its children (a "travel" rule covers flights, hotels and
car rentals); a rule on a child never covers its parent (a "fast_food" rule does not cover
a sit-down "dining" purchase). The engine sees only these ids; the model (Phase 2) must
pick one, or say it cannot.
"""

from __future__ import annotations

import re

#: category id -> parent id (None for a top-level category)
CATEGORIES: dict[str, str | None] = {
    "groceries": None,
    "dining": None,
    "fast_food": "dining",
    "gas": None,  # gas stations and EV charging, which issuers always pair
    "travel": None,
    "flights": "travel",
    "hotels": "travel",
    "car_rental": "travel",
    "transit": None,  # rideshare, taxis, trains, buses, parking, tolls
    "streaming": None,
    "entertainment": None,  # live events, movie theaters, attractions
    "drugstore": None,
    "online_shopping": None,
    "wholesale_clubs": None,
    "home_improvement": None,
    "utilities": None,
    "phone_plans": None,
    "department_stores": None,
    "electronics": None,
    "other": None,
}

#: wildcard used in a rule's categories: every category
ANY = "*"

_ALIASES: dict[str, str] = {
    "restaurant": "dining",
    "restaurants": "dining",
    "dining": "dining",
    "takeout": "dining",
    "food delivery": "dining",
    "cafe": "dining",
    "bar": "dining",
    "fast food": "fast_food",
    "supermarket": "groceries",
    "supermarkets": "groceries",
    "grocery": "groceries",
    "grocery store": "groceries",
    "groceries": "groceries",
    "gas": "gas",
    "gas station": "gas",
    "gas stations": "gas",
    "fuel": "gas",
    "gasoline": "gas",
    "ev charging": "gas",
    "travel": "travel",
    "flight": "flights",
    "flights": "flights",
    "airfare": "flights",
    "airline": "flights",
    "hotel": "hotels",
    "hotels": "hotels",
    "lodging": "hotels",
    "car rental": "car_rental",
    "rental car": "car_rental",
    "transit": "transit",
    "rideshare": "transit",
    "taxi": "transit",
    "train": "transit",
    "parking": "transit",
    "tolls": "transit",
    "streaming": "streaming",
    "streaming service": "streaming",
    "entertainment": "entertainment",
    "movies": "entertainment",
    "concert": "entertainment",
    "concerts": "entertainment",
    "live events": "entertainment",
    "drugstore": "drugstore",
    "drugstores": "drugstore",
    "pharmacy": "drugstore",
    "online shopping": "online_shopping",
    "online": "online_shopping",
    "wholesale club": "wholesale_clubs",
    "wholesale clubs": "wholesale_clubs",
    "home improvement": "home_improvement",
    "hardware store": "home_improvement",
    "utilities": "utilities",
    "utility": "utilities",
    "phone": "phone_plans",
    "phone plan": "phone_plans",
    "cell phone": "phone_plans",
    "department store": "department_stores",
    "department stores": "department_stores",
    "electronics": "electronics",
    "electronics store": "electronics",
    "other": "other",
    "everything else": "other",
}


def normalize_category(text: str) -> str | None:
    """A category id for ``text`` (an id or a common phrase), or None if it isn't known."""
    key = re.sub(r"[\s_\-]+", " ", text.strip().lower())
    if key.replace(" ", "_") in CATEGORIES:
        return key.replace(" ", "_")
    return _ALIASES.get(key)


def covers(rule_category: str, purchase_category: str) -> bool:
    """Whether a rule on ``rule_category`` applies to a purchase in ``purchase_category``."""
    if rule_category in (ANY, purchase_category):
        return True
    parent = CATEGORIES.get(purchase_category)
    while parent is not None:
        if parent == rule_category:
            return True
        parent = CATEGORIES.get(parent)
    return False
