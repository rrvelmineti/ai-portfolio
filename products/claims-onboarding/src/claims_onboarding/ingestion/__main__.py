"""``python -m claims_onboarding.ingestion``:

- ``purge``: delete expired raw files (owner job);
- ``rewrap [--dry-run | --check]``: re-encrypt the file-key-wrapped values under the first key in
  ``CLAIMS_FILE_KEYS`` so an old key can be removed (``--check`` exits 1 while any value is still
  under an older key; ``--dry-run`` only reports);
- ``poll [--source ID]``: poll every watch folder that is due (or one source), what a
  scheduler or the compose demo runs. It needs ``DATABASE_URL`` and the claims keys
  (``CLAIMS_FILE_KEYS``, ``CLAIMS_HASH_KEYS``, ``CLAIMS_STORAGE``), and prints one line per
  source with counts and an error code, never a credential.
"""

from __future__ import annotations

import sys
import uuid

from ai_platform_common.context import request_context
from ai_platform_common.db import database_url, get_engine, make_session_factory, session_scope
from ai_platform_common.logging import configure_logging

from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.ingestion.retention import purge_expired_raw, retention_days
from claims_onboarding.ingestion.storage import store_from_env
from claims_onboarding.watch import Tuning, poll_due

USAGE = (
    "usage: python -m claims_onboarding.ingestion purge | poll [--source ID] "
    "| rewrap [--dry-run | --check]\n"
)


def _purge() -> int:
    engine = get_engine(database_url())
    try:
        factory = make_session_factory(engine)
        with request_context(f"claims-purge-{uuid.uuid4()}"), session_scope(factory) as session:
            deleted = purge_expired_raw(session, store_from_env(), days=retention_days())
    finally:
        engine.dispose()
    sys.stdout.write(f"raw files deleted: {deleted}\n")
    return 0


def _rewrap(dry_run: bool, check: bool) -> int:
    from claims_onboarding.ingestion.crypto import FileKeys, KeyConfigError
    from claims_onboarding.ingestion.rewrap import rewrap, scan, summary

    keys = FileKeys.from_env()
    engine = get_engine(database_url())
    try:
        factory = make_session_factory(engine)
        with request_context(f"claims-rewrap-{uuid.uuid4()}"), session_scope(factory) as session:
            counts = scan(session, keys) if check else rewrap(session, keys, dry_run=dry_run)
    except KeyConfigError as exc:
        sys.stdout.write(f"error: {exc}\n")
        return 1
    finally:
        engine.dispose()
    sys.stdout.write(summary(counts) + "\n")
    stale = sum(c.stale for c in counts)
    if check:
        sys.stdout.write("old keys still needed\n" if stale else "old keys can be removed\n")
        return 1 if stale else 0
    if dry_run:
        sys.stdout.write(f"would rewrap {stale} value(s)\n")
    else:
        sys.stdout.write(f"rewrapped {stale} value(s); old keys can now be removed\n")
    return 0


def _poll(only: uuid.UUID | None) -> int:
    ing = Ingestion.from_env()
    engine = get_engine(database_url())
    try:
        factory = make_session_factory(engine)
        with request_context(f"claims-poll-{uuid.uuid4()}"):
            results = poll_due(factory, ing, only=only, tuning=Tuning.from_env())
    finally:
        engine.dispose()
    failed = 0
    for r in results:
        counts = " ".join(f"{k}={v}" for k, v in r.to_json().items()
                          if k != "source_id" and v not in (0, False, None))  # fmt: skip
        sys.stdout.write(f"source {r.source_id}: {counts or 'nothing new'}\n")
        failed += int(r.error is not None)
    if not results:
        sys.stdout.write("no watch folders due\n")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ["purge"]:
        configure_logging("WARNING")
        return _purge()
    if args[:1] == ["poll"] and len(args) in (1, 3) and (len(args) == 1 or args[1] == "--source"):
        try:
            only = uuid.UUID(args[2]) if len(args) == 3 else None
        except ValueError:
            sys.stderr.write("error: --source needs a source id (a UUID)\n")
            return 2
        configure_logging("WARNING")
        return _poll(only)
    if args[:1] == ["rewrap"] and set(args[1:]) <= {"--dry-run", "--check"} and len(args) <= 2:
        configure_logging("WARNING")
        return _rewrap("--dry-run" in args, "--check" in args)
    sys.stderr.write(USAGE)
    return 2


if __name__ == "__main__":
    sys.exit(main())
