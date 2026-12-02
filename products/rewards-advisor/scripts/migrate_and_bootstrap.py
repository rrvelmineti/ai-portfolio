"""Migrate the Rewards database and bootstrap its least-privilege app role (owner role).

Run by ``rewards-deploy.yml`` before each deploy, with the owner credentials that exist
only as Actions secrets. It reads ``REWARDS_OWNER_DATABASE_URL`` and
``REWARDS_APP_DB_PASSWORD`` and nothing else: never the bare ``DATABASE_URL`` that the
Claims scripts use, so it cannot touch the Claims database by accident.
"""

from __future__ import annotations

import sys

from ai_platform_common.config import get_env
from ai_platform_common.logging import configure_logging
from ai_platform_demo.roles import BootstrapError, bootstrap_app_role, migrate_all
from rewards_advisor.db import REWARDS_GRANTS
from rewards_advisor.settings import APP_DB_PASSWORD_VAR, APP_DB_ROLE, OWNER_DATABASE_URL_VAR


def main() -> int:
    configure_logging("WARNING")
    owner_url = get_env(OWNER_DATABASE_URL_VAR)
    password = get_env(APP_DB_PASSWORD_VAR)
    missing = [n for n, v in ((OWNER_DATABASE_URL_VAR, owner_url), (APP_DB_PASSWORD_VAR, password))
               if not v]  # fmt: skip
    if owner_url is None or password is None:
        print(f"missing env vars: {', '.join(missing)}", file=sys.stderr)
        return 2
    try:
        migrate_all(owner_url)
        bootstrap_app_role(owner_url, password, role=APP_DB_ROLE, extra_grants=REWARDS_GRANTS)
    except BootstrapError as exc:
        print(f"bootstrap refused: {exc}", file=sys.stderr)
        return 1
    print(f"migrated; app role '{APP_DB_ROLE}' bootstrapped with least-privilege grants")
    return 0


if __name__ == "__main__":
    sys.exit(main())
