"""Regenerate ``products/rewards-advisor/docs/wallet-results.md`` from the optimiser.

uv run python products/rewards-advisor/scripts/wallet_report.py [--check]
"""

from __future__ import annotations

import sys

from rewards_advisor.wallet.report import WALLET_RESULTS_PATH, render


def main(argv: list[str]) -> int:
    text = render()
    if "--check" in argv:
        if WALLET_RESULTS_PATH.read_text("utf-8") != text:
            print(f"{WALLET_RESULTS_PATH} is out of date; run this script without --check")
            return 1
        print("wallet results are current")
        return 0
    WALLET_RESULTS_PATH.write_text(text, "utf-8")
    print(f"wrote {WALLET_RESULTS_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
