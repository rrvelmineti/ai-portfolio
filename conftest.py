"""Repo-wide test isolation: no test sees a live credential unless it is marked ``live``,
and none inherits the deployment's own settings.

A developer's shell (or ``.env``) often holds real keys. Without this, a test that builds a
config from the environment can quietly call a real provider, post to a real Slack channel
or write to a real CRM (this happened: a demo-story test synced to a real HubSpot account).

- Every credential below is removed from the environment for every test.
- Deployment settings (the ones ``render.yaml`` sets: usage caps, the Gemini embedder, the
  guard classifiers, ...) are removed too. A run on a host that exports them (a QA deployment)
  used to change what the suite exercised: with ``MAPPING_EMBEDDER=gemini`` and the recording
  gateway, retrieval failed before the model call and tests saw zero calls. A test that needs
  one sets it itself. The *profile* variables (``DEPLOY_PROFILE``, ``CLAIMS_FREE_TEXT``,
  ``GUARDRAILS_SPACY_MODEL``) are kept: CI runs the whole suite once per profile on purpose.
- A test marked ``@pytest.mark.live`` keeps them, and runs only with ``RUN_LIVE=1``;
  otherwise it is skipped, with the reason shown.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

# Exact names of keys, tokens and endpoints that reach a real service.
LIVE_CREDENTIAL_NAMES: frozenset[str] = frozenset({
    # model providers (the gateway's registry)
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY",
    "GOOGLE_API_KEY", "HF_TOKEN", "HUGGINGFACEHUB_API_TOKEN",
    # AWS (Bedrock and anything else boto3 would pick up)
    "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_PROFILE", "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_WEB_IDENTITY_TOKEN_FILE",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    # integrations (claims onboarding, 7a and 7b)
    "SLACK_WEBHOOK_URL", "GITHUB_TOKEN", "GH_TOKEN", "WEBHOOK_SECRET",
    # tracing and error reporting
    "SENTRY_DSN",
})  # fmt: skip

# Whole families: every variable with one of these prefixes is removed.
LIVE_CREDENTIAL_PREFIXES: tuple[str, ...] = (
    "HUBSPOT_",  # token, tenant and mapping file
    "GITHUB_DISPATCH_",  # follow-up issue dispatch (token, repo, workflow, ref)
    "AZURE_OPENAI_",
    "LANGSMITH_", "LANGCHAIN_",
)  # fmt: skip


# Deployment settings no test may inherit (profile variables are deliberately not here).
DEPLOYMENT_SETTING_NAMES: frozenset[str] = frozenset({
    "START_APP", "APP_ENV", "RUNTIME_PROFILE", "MAPPING_EMBEDDER", "DEMO_AI_CAPS",
    "GUARD_ML_CLASSIFIER", "GUARD_LLM_CLASSIFIER", "GUARD_LLM_CLASSIFIER_SCOPE",
    "GUARD_LLM_CLASSIFIER_MODEL", "RECURRING_AUTO_ACCEPT_TENANTS", "CLAIMS_STORAGE",
    "CLAIMS_STORAGE_DIR", "DEMO_AI_GUEST_DAILY_CAP", "DEMO_AI_DAILY_CAP", "DEMO_AI_MONTHLY_CAP",
    "DEMO_AI_RATE_LIMIT", "DEMO_AI_REHEARSAL_DAILY_CAP", "DEMO_AI_REHEARSAL_MONTHLY_CAP",
    "DEMO_REHEARSAL_USERS", "DEMO_CLIENT_GUEST_DAILY_CAP", "SENSITIVE_DATA_MODE",
    "SENSITIVE_DATA_BAA_SIGNED",
})  # fmt: skip


def deployment_settings_in(environ: dict[str, str] | os._Environ[str]) -> list[str]:
    """The names (never the values) of deployment settings currently set."""
    return sorted(n for n in environ if n in DEPLOYMENT_SETTING_NAMES)


def live_credentials_in(environ: dict[str, str] | os._Environ[str]) -> list[str]:
    """The names (never the values) of live credentials currently set."""
    return sorted(n for n in environ if n in LIVE_CREDENTIAL_NAMES
                  or n.startswith(LIVE_CREDENTIAL_PREFIXES))  # fmt: skip


def run_live() -> bool:
    return os.environ.get("RUN_LIVE") == "1"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if run_live():
        return
    skip = pytest.mark.skip(reason="live test: set RUN_LIVE=1 (and the provider keys) to run it")
    for item in items:
        if item.get_closest_marker("live") is not None:
            item.add_marker(skip)


@pytest.fixture(scope="session", autouse=True)
def _no_live_credentials_for_the_session() -> Iterator[None]:
    """Also covers anything read at session scope or import time (before a test starts)."""
    if run_live():
        yield
        return
    with pytest.MonkeyPatch.context() as mp:
        for name in live_credentials_in(os.environ) + deployment_settings_in(os.environ):
            mp.delenv(name)
        yield


@pytest.fixture(autouse=True)
def _no_live_credentials(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every live credential for each test, unless it is a ``live`` test."""
    if request.node.get_closest_marker("live") is not None and run_live():
        return
    for name in live_credentials_in(os.environ):
        monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def _no_deployment_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts from the defaults, whatever the host exports (see the docstring)."""
    for name in deployment_settings_in(os.environ):
        monkeypatch.delenv(name)


@pytest.fixture
def full_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the full profile for a test (or module) that asserts the *full* profile's own
    behaviour: spaCy ``lg`` name quality, free text scanned, staff text shown to the assistant.
    The light matrix leg then still runs everything that is profile-neutral, and the light
    behaviours have tests that pin the light profile themselves."""
    monkeypatch.setenv("DEPLOY_PROFILE", "full")
    monkeypatch.setenv("CLAIMS_FREE_TEXT", "scan")
    monkeypatch.setenv("GUARDRAILS_SPACY_MODEL", "en_core_web_lg")
