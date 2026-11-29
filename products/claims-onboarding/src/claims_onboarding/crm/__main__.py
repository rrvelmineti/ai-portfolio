"""``python -m claims_onboarding.crm setup | reconcile``.

- ``setup [--prune-default-stages]``: create the custom properties and the pipeline stages in
  HubSpot (idempotent; see ``crm/setup.py``).
- ``reconcile [--client CODE]``: re-sync every client's current stage, counts and link from
  the database, which fixes drift (a record edited by hand, a missed delivery).

Both need ``HUBSPOT_TOKEN`` and ``HUBSPOT_TENANT`` (default-deny: nothing syncs for a tenant
that isn't named). Output is counts and labels, never the token.
"""

from __future__ import annotations

import sys

from ai_platform_auth import TenantScope
from ai_platform_auth.models import Tenant
from ai_platform_common.db import database_url, get_engine, make_session_factory
from ai_platform_common.logging import configure_logging
from sqlalchemy import select

from claims_onboarding.crm import config as crm_config
from claims_onboarding.crm import setup as crm_setup
from claims_onboarding.crm import snapshot
from claims_onboarding.crm.hubspot import HubSpotClient, HubSpotError
from claims_onboarding.crm.sync import Syncer
from claims_onboarding.models import Client
from claims_onboarding.notify.config import NotifyConfig
from claims_onboarding.notify.transport import HttpTransport, Requester

USAGE = ("usage: python -m claims_onboarding.crm setup [--prune-default-stages] | "
         "reconcile [--client CODE]\n")  # fmt: skip


def _hub(requester: Requester | None = None) -> tuple[HubSpotClient, NotifyConfig]:
    cfg = NotifyConfig.from_env()
    if not cfg.hubspot_enabled or cfg.hubspot_token is None:
        raise SystemExit("error: set HUBSPOT_TOKEN and HUBSPOT_TENANT (nothing syncs unless a "
                         "tenant is named)\n")  # fmt: skip
    return HubSpotClient(cfg.hubspot_token, requester or HttpTransport()), cfg


def main(argv: list[str] | None = None, *, requester: Requester | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    configure_logging("WARNING")
    try:
        if args[:1] == ["setup"] and args[1:] in ([], ["--prune-default-stages"]):
            hub, _ = _hub(requester)
            report = crm_setup.run(hub, crm_config.load(), prune_default_stages=bool(args[1:]))
            for key, value in report.items():
                sys.stdout.write(f"{key}: {value}\n")
            return 0
        if args[:1] == ["reconcile"] and (
            len(args) == 1 or (len(args) == 3 and args[1] == "--client")
        ):
            return _reconcile(requester, args[2] if len(args) == 3 else None)
    except SystemExit as exc:
        sys.stderr.write(str(exc.code))
        return 2
    except (HubSpotError, crm_config.CrmConfigError) as exc:
        sys.stderr.write(f"error: {getattr(exc, 'code', str(exc))}\n")
        return 1
    sys.stderr.write(USAGE)
    return 2


def _reconcile(requester: Requester | None, only: str | None) -> int:
    hub, cfg = _hub(requester)
    mapping = crm_config.load()
    engine = get_engine(database_url())
    try:
        factory = make_session_factory(engine)
        with factory() as session:
            tenant = session.scalar(select(Tenant).where(Tenant.slug == cfg.hubspot_tenant))
            if tenant is None:
                sys.stderr.write("error: the HUBSPOT_TENANT tenant doesn't exist\n")
                return 2
            scope = TenantScope(tenant.id)
            ids = None
            if only is not None:
                ids = list(session.scalars(scope.apply(select(Client.id), Client)
                                           .where(Client.code == only)))  # fmt: skip
                if not ids:
                    sys.stderr.write("error: no such client\n")
                    return 2
            snaps = snapshot.for_clients(session, scope, ids, mapping, cfg.base_url)
            result = Syncer(hub, mapping).sync(snaps)
    finally:
        engine.dispose()
    sys.stdout.write(f"clients={len(snaps)} companies={result.companies} deals={result.deals} "
                     f"kept_at_{mapping.final_stage.lower().replace(' ', '_')}="
                     f"{result.kept_final}\n")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
