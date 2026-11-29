"""``python -m claims_onboarding.notify retry``: deliver what is still pending (what a
scheduler runs; the app also does this when it starts). Needs ``DATABASE_URL`` and
``CLAIMS_FILE_KEYS`` (for subscribers' sealed secrets). Prints counts, never a URL."""

from __future__ import annotations

import sys

from ai_platform_common.config import get_env
from ai_platform_common.db import database_url, get_engine, make_session_factory
from ai_platform_common.logging import configure_logging

from claims_onboarding.ingestion.crypto import FileKeys
from claims_onboarding.notify.delivery import Notifier

USAGE = "usage: python -m claims_onboarding.notify retry\n"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["retry"]:
        sys.stderr.write(USAGE)
        return 2
    configure_logging("WARNING")
    engine = get_engine(database_url())
    try:
        keys = FileKeys.from_env() if get_env("CLAIMS_FILE_KEYS") else None
        counts = Notifier(make_session_factory(engine), file_keys=keys).deliver()
    finally:
        engine.dispose()
    sys.stdout.write(f"sent={counts['sent']} retry={counts['retry']} dead={counts['dead']}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
