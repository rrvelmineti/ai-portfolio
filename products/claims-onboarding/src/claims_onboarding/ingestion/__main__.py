"""``python -m claims_onboarding.ingestion purge``: delete expired raw files (owner job)."""

from __future__ import annotations

import sys
import uuid

from ai_platform_common.context import request_context
from ai_platform_common.db import database_url, get_engine, make_session_factory, session_scope
from ai_platform_common.logging import configure_logging

from claims_onboarding.ingestion.retention import purge_expired_raw, retention_days
from claims_onboarding.ingestion.storage import store_from_env


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["purge"]:
        sys.stderr.write("usage: python -m claims_onboarding.ingestion purge\n")
        return 2
    configure_logging("WARNING")
    engine = get_engine(database_url())
    try:
        factory = make_session_factory(engine)
        with request_context(f"claims-purge-{uuid.uuid4()}"), session_scope(factory) as session:
            deleted = purge_expired_raw(session, store_from_env(), days=retention_days())
    finally:
        engine.dispose()
    sys.stdout.write(f"raw files deleted: {deleted}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
