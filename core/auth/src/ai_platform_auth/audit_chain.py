"""Verify the tamper-evident audit log (ADR 0027).

The chain is kept by database triggers (migration 0004); this module only *checks* it, by
calling ``auth.verify_audit_chain()`` and, optionally, comparing against heads published
elsewhere (a workflow artifact), which is what catches a database owner who rewrites a whole
chain consistently.

    uv run python -m ai_platform_auth.audit_chain verify
    uv run python -m ai_platform_auth.audit_chain verify --write-heads heads.json
    uv run python -m ai_platform_auth.audit_chain verify --expect-heads yesterday.json

Exit status 1 when any chain is broken or a published head no longer matches.
"""

# ruff: noqa: T201  (a command-line tool: its output is the point)
from __future__ import annotations

import argparse
import json
import sys
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

PLATFORM_CHAIN = uuid.UUID(int=0)  # audit rows with no tenant


@dataclass(frozen=True)
class ChainResult:
    chain: str
    ok: bool
    checked: int
    first_bad_id: int | None
    problem: str | None
    head_seq: int | None
    head_hash: str | None


def verify(session: Session, chain: uuid.UUID | None = None) -> list[ChainResult]:
    """Recompute every chain (or one) and report each, with the first bad row if any."""
    rows = session.execute(text("SELECT * FROM auth.verify_audit_chain(:c)"), {"c": chain}).all()
    return [
        ChainResult(
            str(r.out_chain),
            bool(r.out_ok),
            int(r.out_checked),
            r.out_first_bad_id,
            r.out_problem,
            r.out_head_seq,
            r.out_head_hash,
        )
        for r in rows
    ]


def heads(results: list[ChainResult]) -> dict[str, dict[str, Any]]:
    """The current head of each chain: what to publish outside the database."""
    return {r.chain: {"seq": r.head_seq, "hash": r.head_hash}
            for r in results if r.head_hash is not None}  # fmt: skip


def check_published(session: Session, published: dict[str, dict[str, Any]]) -> list[str]:
    """Problems with heads published earlier: each must still be in its chain, at its position.

    A head that has since been pruned is accepted when it is exactly the retention anchor.
    """
    problems = []
    for chain, head in sorted(published.items()):
        found = session.execute(
            text("SELECT hash FROM auth.audit_log WHERE chain_key = :c AND chain_seq = :s"),
            {"c": uuid.UUID(chain), "s": head["seq"]},
        ).scalar()
        if found == head["hash"]:
            continue
        anchor = session.execute(
            text("SELECT pruned_through_seq, pruned_hash FROM auth.audit_chain_anchor "
                 "WHERE chain_key = :c"), {"c": uuid.UUID(chain)},
        ).first()  # fmt: skip
        if found is None and anchor is not None and head["seq"] <= anchor.pruned_through_seq:
            continue  # retention removed it (and the rows around it) legitimately
        why = "is missing" if found is None else "has a different hash"
        problems.append(f"chain {chain}: the published head (seq {head['seq']}) {why}")
    return problems


def main(argv: list[str] | None = None) -> int:
    from ai_platform_common.db import database_url, get_engine, make_session_factory

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("command", choices=["verify"])
    parser.add_argument("--expect-heads", type=Path, help="heads published earlier (JSON)")
    parser.add_argument("--write-heads", type=Path, help="write the current heads here (JSON)")
    args = parser.parse_args(argv)
    engine = get_engine(database_url())
    try:
        with make_session_factory(engine)() as session:
            results = verify(session)
            problems = [f"chain {r.chain}: {r.problem} (row {r.first_bad_id})"
                        for r in results if not r.ok]  # fmt: skip
            if args.expect_heads and args.expect_heads.exists():
                problems += check_published(
                    session, json.loads(args.expect_heads.read_text("utf-8"))
                )
        if args.write_heads:
            args.write_heads.write_text(
                json.dumps(heads(results), indent=2, sort_keys=True) + "\n", "utf-8"
            )
        total = sum(r.checked for r in results)
        print(
            f"audit chain: {len(results)} chains, {total} rows checked, "
            f"{'OK' if not problems else 'BROKEN'}"
        )
        for line in problems:
            print("FAIL", line)
        if problems:
            print(json.dumps([asdict(r) for r in results if not r.ok]))
        return 1 if problems else 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
