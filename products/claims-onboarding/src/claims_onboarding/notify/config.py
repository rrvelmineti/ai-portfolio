"""Where events go, from the environment. Nothing here is stored or logged: the Slack URL
and the GitHub token are secrets (``repr`` hides them) read when a delivery is made."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ai_platform_common.config import get_env

SLACK_HOST = "hooks.slack.com"
_REPO = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
_WORKFLOW = re.compile(r"^[A-Za-z0-9_.-]{1,100}\.ya?ml$")
_REF = re.compile(r"^[A-Za-z0-9_./-]{1,100}$")


@dataclass(frozen=True)
class NotifyConfig:
    slack_url: str | None = field(default=None, repr=False)
    github_repo: str | None = None
    github_workflow: str = "claims-followup.yml"
    github_ref: str = "main"
    github_token: str | None = field(default=None, repr=False)
    base_url: str = "http://127.0.0.1:8081"
    hubspot_token: str | None = field(default=None, repr=False)
    hubspot_tenant: str | None = None  # default-deny: nothing syncs unless a tenant is named

    @property
    def slack_enabled(self) -> bool:
        if not self.slack_url:
            return False
        parts = urlsplit(self.slack_url)
        return (parts.scheme == "https" and parts.hostname == SLACK_HOST
                and parts.path.startswith("/services/") and not parts.username)  # fmt: skip

    @property
    def github_enabled(self) -> bool:
        return bool(
            self.github_token and self.github_repo and _REPO.fullmatch(self.github_repo)
            and _WORKFLOW.fullmatch(self.github_workflow) and _REF.fullmatch(self.github_ref)
        )  # fmt: skip

    @property
    def hubspot_enabled(self) -> bool:
        return bool(self.hubspot_token and self.hubspot_tenant)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> NotifyConfig:
        def get(name: str) -> str | None:
            return get_env(name, environ)

        return cls(
            slack_url=get("SLACK_WEBHOOK_URL"),
            github_repo=get("GITHUB_DISPATCH_REPO"),
            github_workflow=get("GITHUB_DISPATCH_WORKFLOW") or "claims-followup.yml",
            github_ref=get("GITHUB_DISPATCH_REF") or "main",
            github_token=get("GITHUB_DISPATCH_TOKEN"),
            base_url=(get("APP_BASE_URL") or "http://127.0.0.1:8081").rstrip("/"),
            hubspot_token=get("HUBSPOT_TOKEN"),
            hubspot_tenant=get("HUBSPOT_TENANT"),
        )
