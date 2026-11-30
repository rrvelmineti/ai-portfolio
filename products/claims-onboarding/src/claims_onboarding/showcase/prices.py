"""The committed price table (``docs/prices.json``) and the estimates built from it.

The demo runs on free tiers. These prices only answer "what would this cost at paid
rates?", and every figure built from them is labelled an estimate."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from claims_onboarding.synthetic.dictionary import DOCS_DIR

_PER = 1_000_000


@dataclass(frozen=True)
class Price:
    provider: str
    model: str
    input_per_1m: float
    output_per_1m: float
    source: str


def load_prices(docs_dir: Path = DOCS_DIR) -> tuple[str, dict[tuple[str, str], Price]]:
    """``(as_of, {(provider, model): Price})`` from the committed table."""
    data = json.loads((docs_dir / "prices.json").read_text("utf-8"))
    table = {(p["provider"], p["model"]): Price(p["provider"], p["model"], float(p["input_per_1m"]),
                                                float(p["output_per_1m"]), p["source"])
             for p in data["prices"]}  # fmt: skip
    return str(data["as_of"]), table


def estimate_usd(price: Price, input_tokens: int, output_tokens: int) -> float:
    """What these tokens would cost at the table's paid rates."""
    return (input_tokens * price.input_per_1m + output_tokens * price.output_per_1m) / _PER
