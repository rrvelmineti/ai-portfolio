"""Regenerate ``products/rewards-advisor/docs/rules-results.md`` from the engine.

    uv run python products/rewards-advisor/scripts/rules_report.py [--check]

``--check`` exits 1 when the committed page is out of date instead of writing it.
"""

from __future__ import annotations

import sys

from rewards_advisor.rules.report import RESULTS_PATH, render


def main(argv: list[str]) -> int:
    text = render()
    if "--check" in argv:
        if RESULTS_PATH.read_text("utf-8") != text:
            print(f"{RESULTS_PATH} is out of date; run this script without --check")
            return 1
        print("rules results are current")
        return 0
    RESULTS_PATH.write_text(text, "utf-8")
    print(f"wrote {RESULTS_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
