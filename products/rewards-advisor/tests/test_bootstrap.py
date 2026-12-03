"""The Rewards deploy script: its own role, least privilege, and nothing from Claims."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
from rewards_advisor.settings import (
    APP_DB_PASSWORD_VAR,
    APP_DB_ROLE,
    OWNER_DATABASE_URL_VAR,
)
from sqlalchemy import URL, create_engine, text
from sqlalchemy.exc import ProgrammingError

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "migrate_and_bootstrap.py"
PASSWORD = "synthetic-rewards-app-pass-1"  # noqa: S105 - test value


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("rewards_migrate_and_bootstrap", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_refuses_without_its_own_variables(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in (OWNER_DATABASE_URL_VAR, APP_DB_PASSWORD_VAR):
        monkeypatch.delenv(name, raising=False)
    # the Claims script's names are set, and must not be used
    monkeypatch.setenv("OWNER_DATABASE_URL", "postgresql://claims-owner/claims")
    monkeypatch.setenv("APP_DB_PASSWORD", "claims-password")
    monkeypatch.setenv("DATABASE_URL", "postgresql://claims-owner/claims")
    assert _script().main() == 2
    err = capsys.readouterr().err
    assert OWNER_DATABASE_URL_VAR in err and APP_DB_PASSWORD_VAR in err


@pytest.fixture
def clean_role(admin_url: URL) -> Iterator[None]:
    def drop() -> None:
        engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            conn.execute(text(f'DROP ROLE IF EXISTS "{APP_DB_ROLE}"'))
        engine.dispose()

    drop()
    yield
    drop()


def test_bootstrap_creates_the_rewards_role_with_least_privilege(
    clean_role: None, migrated_url: URL, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(OWNER_DATABASE_URL_VAR, migrated_url.render_as_string(hide_password=False))
    monkeypatch.setenv(APP_DB_PASSWORD_VAR, PASSWORD)
    assert _script().main() == 0
    assert _script().main() == 0  # idempotent: safe on every deploy
    app_url = migrated_url.set(username=APP_DB_ROLE, password=PASSWORD)
    engine = create_engine(app_url)
    with engine.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM auth.tenants")).scalar() == 0
    with pytest.raises(ProgrammingError), engine.begin() as conn:
        conn.execute(text("CREATE TABLE rewards_ddl_attempt (id int)"))
    with pytest.raises(ProgrammingError), engine.begin() as conn:
        conn.execute(text("DELETE FROM auth.audit_log"))
    engine.dispose()
    assert APP_DB_ROLE != "ai_portfolio_app"  # never the Claims role
