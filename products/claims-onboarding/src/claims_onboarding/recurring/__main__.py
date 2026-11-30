"""``python -m claims_onboarding.recurring digest | backfill``.

- ``digest [--hours N]``: queue the daily digest (counts only) for every tenant that had
  recurring files in the period, and deliver it (Slack and subscribers). Run once a day.
- ``backfill``: give each client that went live before Phase 8 a mapping v1 from its earliest
  live file, so its next file is recognised as recurring.

Needs ``DATABASE_URL``. Prints counts, never a name or a URL."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta

from ai_platform_auth import TenantScope
from ai_platform_auth.models import Tenant
from ai_platform_common.config import get_env
from ai_platform_common.db import database_url, get_engine, make_session_factory
from ai_platform_common.logging import configure_logging
from sqlalchemy import select

from claims_onboarding.ingestion.crypto import FileKeys
from claims_onboarding.models import RecurringCheck
from claims_onboarding.notify import events
from claims_onboarding.notify.delivery import Notifier
from claims_onboarding.recurring import service

USAGE = "usage: python -m claims_onboarding.recurring digest [--hours N] | backfill\n"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    hours = 24
    if args[:1] == ["digest"] and len(args) in (1, 3) and (len(args) == 1 or args[1] == "--hours"):
        if len(args) == 3:
            try:
                hours = int(args[2])
            except ValueError:
                sys.stderr.write(USAGE)
                return 2
        command = "digest"
    elif args == ["backfill"]:
        command = "backfill"
    else:
        sys.stderr.write(USAGE)
        return 2
    configure_logging("WARNING")
    engine = get_engine(database_url())
    factory = make_session_factory(engine)
    try:
        with factory() as session:
            if command == "backfill":
                made = 0
                for tenant in session.scalars(select(Tenant)):
                    scope = TenantScope(tenant.id)
                    made += service.backfill_versions(
                        session, scope, service.system_user(session, tenant.id)
                    )
                session.commit()
                sys.stdout.write(f"versions_created={made}\n")
                return 0
            since = datetime.now(UTC) - timedelta(hours=hours)
            tenants = list(session.scalars(
                select(RecurringCheck.tenant_id).where(RecurringCheck.created_at >= since)
                .distinct()))  # fmt: skip
            queued = 0
            for tenant_id in tenants:
                scope = TenantScope(tenant_id)
                counts = service.digest_counts(session, scope, hours=hours)
                queued += len(events.emit_digest(session, scope, counts))
            session.commit()
        keys = FileKeys.from_env() if get_env("CLAIMS_FILE_KEYS") else None
        sent = Notifier(factory, file_keys=keys).deliver()
        sys.stdout.write(f"tenants={len(tenants)} queued={queued} sent={sent['sent']} "
                         f"retry={sent['retry']} dead={sent['dead']}\n")  # fmt: skip
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
