"""Fill the results blocks in README.md, docs/case-study.md and docs/demo-script.md from the
committed results docs (the registry in ``claims_onboarding.showcase.results``).

    uv run python scripts/render_results.py          # check: exit 1 if a document is stale
    uv run python scripts/render_results.py --write  # rewrite the blocks
"""

from __future__ import annotations

import argparse
import sys

from claims_onboarding.showcase.results import stale_documents


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="rewrite stale blocks")
    args = parser.parse_args(argv)
    stale = stale_documents(write=args.write)
    for rel in stale:
        print(("updated " if args.write else "stale: ") + rel)
    return 0 if args.write or not stale else 1


if __name__ == "__main__":
    sys.exit(main())
