"""Seed the walkthrough story into the demo tenant (local demo only; see
docs/demo-walkthrough.md). Run after scripts/seed_demo.py, with the OWNER database URL:

    DATABASE_URL=... CLAIMS_FILE_KEYS=... CLAIMS_HASH_KEYS=... CLAIMS_STORAGE=local \
    CLAIMS_STORAGE_DIR=... uv run python scripts/seed_walkthrough.py [--reset]

Leaves an existing story alone unless --reset (which clears the tenant's claims data and
rebuilds it). Prints file ids and statuses, never secrets.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid

from ai_platform_common.context import request_context
from ai_platform_common.db import database_url, get_engine, make_session_factory, session_scope
from ai_platform_common.logging import configure_logging
from claims_onboarding import watch
from claims_onboarding.demo_story import StoryError, seed_story
from claims_onboarding.demo_watch import SftpTarget, ensure_drop_bucket, seed_watch_folder
from claims_onboarding.ingestion.pipeline import Ingestion


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed the local walkthrough story.")
    parser.add_argument("--reset", action="store_true", help="clear and rebuild the story")
    parser.add_argument(
        "--no-watch-folder",
        action="store_true",
        help="skip client 1's SFTP source even if DEMO_SFTP_HOST is set",
    )
    args = parser.parse_args(argv)
    configure_logging("WARNING")
    try:
        ing = Ingestion.from_env()
        engine = get_engine(database_url())
    except Exception as exc:  # noqa: BLE001 - config problems: explain and exit non-zero
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        factory = make_session_factory(engine)
        with request_context(f"walkthrough-{uuid.uuid4()}"), session_scope(factory) as session:
            result = seed_story(session, ing, reset=args.reset)
            if (host := os.environ.get("DEMO_SFTP_HOST")) and not args.no_watch_folder:
                # local demo only: client 1's SFTP source and its waiting file
                target = SftpTarget(host, int(os.environ.get("DEMO_SFTP_PORT", "22")),
                                    os.environ.get("DEMO_SFTP_USER", "claims"),
                                    os.environ["DEMO_SFTP_PASSWORD"])  # fmt: skip
                result |= seed_watch_folder(session, ing, target)
                if endpoint := os.environ.get("DEMO_DROP_ENDPOINT"):
                    result["drop_bucket"] = ensure_drop_bucket(
                        endpoint, os.environ.get("DEMO_DROP_BUCKET", "claims-drop"),
                        os.environ.get("DEMO_DROP_ACCESS_KEY", "claims-dev"),
                        os.environ["DEMO_DROP_SECRET_KEY"])  # fmt: skip
    except (StoryError, watch.SourceInvalid) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        engine.dispose()
    for key, value in result.items():
        print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
