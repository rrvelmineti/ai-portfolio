"""Rewards Advisor tests. The ones that need a real Postgres (roles, grants) use
``TEST_DATABASE_URL`` and skip without it, except in CI, which sets ``REQUIRE_DB_TESTS=1``."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from ai_platform_common.testing import (
    DatabaseUnavailable,
    db_tests_required,
    temporary_database,
    test_database_admin_url,
)
from ai_platform_demo.roles import migrate_all
from sqlalchemy import URL


@pytest.fixture
def admin_url() -> URL:
    try:
        return test_database_admin_url()
    except DatabaseUnavailable:
        if db_tests_required():
            pytest.fail("TEST_DATABASE_URL is not set but REQUIRE_DB_TESTS=1")
        pytest.skip("TEST_DATABASE_URL not set")


@pytest.fixture
def migrated_url(admin_url: URL) -> Iterator[URL]:
    with temporary_database(admin_url, [migrate_all], prefix="rewards") as url:
        yield url
