"""Run the wallet golden scenarios (``eval/wallet_golden.jsonl``) against the optimiser.

Expected values are hand-computed from the card files, with the arithmetic recorded beside them
(``hand_calc``); they are never produced by the optimiser.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from rewards_advisor.wallet.models import WalletError, WalletRequest, WalletResult
from rewards_advisor.wallet.solve import optimize_wallet, wallet_curve

WALLET_GOLDEN_PATH = Path(__file__).resolve().parents[3] / "eval" / "wallet_golden.jsonl"


def load_wallet_scenarios(path: Path = WALLET_GOLDEN_PATH) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]


def _check(result: WalletResult, expect: dict[str, Any], label: str, problems: list[str]) -> None:
    if "cards" in expect and [c.card_id for c in result.cards] != expect["cards"]:
        problems.append(
            f"{label}: cards {[c.card_id for c in result.cards]}, expected {expect['cards']}"
        )
    if "net" in expect and result.net_usd != Decimal(expect["net"]):
        problems.append(f"{label}: net {result.net_usd}, expected {expect['net']}")
    if "selections" in expect:
        got = {
            f"{c.card_id}:{rule}": list(cats)
            for c in result.cards
            for rule, cats in c.selections.items()
        }
        if got != expect["selections"]:
            problems.append(f"{label}: selections {got}, expected {expect['selections']}")
    for cat, card, rule, amount, usd in expect.get("allocations", []):
        match = [
            a for a in result.allocations if (a.category, a.card_id, a.rule_id) == (cat, card, rule)
        ]
        if not match or (match[0].amount, match[0].usd) != (Decimal(amount), Decimal(usd)):
            problems.append(
                f"{label}: allocation {cat}/{card}/{rule} expected {amount} -> {usd}, got {match}"
            )
    if result.warnings:
        problems.append(f"{label}: unexpected warnings {list(result.warnings)}")


def run_wallet(scenario: dict[str, Any]) -> list[str]:
    """Problems found in one scenario (empty when it passed)."""
    problems: list[str] = []
    expect = scenario["expect"]
    try:
        req = WalletRequest.model_validate(scenario["request"])
        if scenario["kind"] == "curve":
            points = wallet_curve(req, expect["up_to"])
            for want, point in zip(expect["points"], points, strict=True):
                _check(point.result, want, f"{want['n']} cards", problems)
            if "baseline" in expect and points[0].result.baseline_usd != Decimal(
                expect["baseline"]
            ):
                problems.append(
                    f"baseline {points[0].result.baseline_usd}, expected {expect['baseline']}"
                )
        else:
            _check(optimize_wallet(req), expect, scenario["id"], problems)
    except (WalletError, ValidationError, ValueError) as exc:
        problems.append(f"unexpected error: {exc}")
    return problems
