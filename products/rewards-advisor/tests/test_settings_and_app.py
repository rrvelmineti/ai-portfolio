"""Settings come from ``REWARDS_`` variables only; the app serves without a database."""

from __future__ import annotations

from fastapi.testclient import TestClient
from rewards_advisor.app import create_app
from rewards_advisor.settings import RewardsSettings


def test_settings_read_only_rewards_variables() -> None:
    env = {
        "DATABASE_URL": "postgresql://claims-owner/claims",  # the Claims name: must be ignored
        "REWARDS_DATABASE_URL": "postgresql://rewards-app/rewards",
        "REWARDS_APP_ENV": "demo",
    }
    settings = RewardsSettings.from_env(env)
    assert settings.database_url == "postgresql://rewards-app/rewards"
    assert settings.hosted_demo


def test_a_bare_database_url_is_never_used() -> None:
    settings = RewardsSettings.from_env({"DATABASE_URL": "postgresql://claims-owner/claims"})
    assert settings.database_url is None
    assert settings.app_env == "dev"
    assert not settings.hosted_demo


def test_app_serves_ops_routes_without_a_database() -> None:
    client = TestClient(create_app(settings=RewardsSettings(database_url=None, app_env="dev")))
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz").json()
    assert ready == {"status": "ok", "database": "not configured"}
    assert client.get("/").json()["product"] == "rewards-advisor"
    assert client.get("/metrics").status_code == 200
    assert client.get("/docs").status_code == 200


def test_hosted_demo_has_no_interactive_docs() -> None:
    client = TestClient(create_app(settings=RewardsSettings(database_url=None, app_env="demo")))
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404


def test_readyz_checks_the_database_when_configured(migrated_url: object) -> None:
    from sqlalchemy import URL

    assert isinstance(migrated_url, URL)
    settings = RewardsSettings(
        database_url=migrated_url.render_as_string(hide_password=False), app_env="dev"
    )
    client = TestClient(create_app(settings=settings))
    assert client.get("/readyz").json() == {"status": "ok", "database": "ok"}


def test_readyz_is_503_when_the_database_is_unreachable() -> None:
    settings = RewardsSettings(
        database_url="postgresql+psycopg://nobody:none@127.0.0.1:1/none", app_env="dev"
    )
    client = TestClient(create_app(settings=settings))
    assert client.get("/readyz").status_code == 503
