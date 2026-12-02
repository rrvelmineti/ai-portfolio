"""Rewards Advisor settings: every product setting is read from a ``REWARDS_`` variable.

The product never reads a bare ``DATABASE_URL``. A shell or CI job that holds the Claims
database URL under that name therefore cannot point this app at the Claims database by
accident (ADR 0029). Secrets come from the environment only.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ai_platform_common.config import get_env

PREFIX = "REWARDS_"
DATABASE_URL_VAR = PREFIX + "DATABASE_URL"
APP_ENV_VAR = PREFIX + "APP_ENV"
OWNER_DATABASE_URL_VAR = PREFIX + "OWNER_DATABASE_URL"
APP_DB_PASSWORD_VAR = PREFIX + "APP_DB_PASSWORD"
APP_DB_ROLE = "rewards_app"  # not the Claims role name: separate database, separate role


@dataclass(frozen=True)
class RewardsSettings:
    """What the running app reads from its environment."""

    database_url: str | None
    app_env: str

    @property
    def hosted_demo(self) -> bool:
        """The public demo: no interactive docs (their CDN scripts need a looser CSP)."""
        return self.app_env == "demo"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> RewardsSettings:
        return cls(
            database_url=get_env(DATABASE_URL_VAR, environ),
            app_env=get_env(APP_ENV_VAR, environ) or "dev",
        )
