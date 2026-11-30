"""The ``manager`` role (ADR 0021): the business decisions, no administration."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from ai_platform_auth.models import ROLE_RANK, Role
from claims_onboarding.app import create_app
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, PASSWORD, Org, make_user


@pytest.fixture
def http(
    ingestion: Any,  # noqa: ANN401
    session_factory: sessionmaker[Session],
    session: Session,
    org_a: Org,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    make_user(session, org_a.tenant, "mia-guest-manager", Role.MANAGER)
    session.commit()
    with TestClient(create_app(session_factory, ingestion=ingestion)) as c:
        yield c


def _token(http: TestClient, org: Org, username: str) -> dict[str, str]:
    r = http.post("/auth/login", data={"username": f"{org.tenant.slug}/{username}",
                                       "password": PASSWORD})  # fmt: skip
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_rank_sits_between_analyst_and_admin() -> None:
    assert ROLE_RANK[Role.ANALYST] < ROLE_RANK[Role.MANAGER] < ROLE_RANK[Role.ADMIN]


def test_manager_decides_but_does_not_administer(http: TestClient, org_a: Org) -> None:
    manager = _token(http, org_a, "mia-guest-manager")
    analyst = _token(http, org_a, org_a.analyst.username)
    admin = _token(http, org_a, org_a.manager.username)
    missing, client_id = uuid.uuid4(), uuid.uuid4()
    decisions = [("post", f"/files/{missing}/signoff", {"approve": True}),
                 ("post", f"/files/{missing}/letter/approve", None),
                 ("post", f"/files/{missing}/accept", {"note": "x"})]  # fmt: skip
    for method, url, body in decisions:
        assert getattr(http, method)(url, json=body, headers=analyst).status_code == 403, url
        # a manager passes the role check (the file doesn't exist, so it is a 404)
        got = getattr(http, method)(url, json=body, headers=manager)
        assert got.status_code != 403, (url, got.text)
    admin_only: list[tuple[str, str, Any]] = [("post", f"/clients/{client_id}/sources", {}),
                  ("get", "/webhooks", None),
                  ("post", "/webhooks", {})]  # fmt: skip
    for method, url, body in admin_only:
        kwargs: dict[str, Any] = {"json": body} if body is not None else {}
        assert getattr(http, method)(url, headers=manager, **kwargs).status_code == 403, url
        assert getattr(http, method)(url, headers=admin, **kwargs).status_code != 403, url


def test_manager_cannot_manage_users(http: TestClient, org_a: Org) -> None:
    manager = _token(http, org_a, "mia-guest-manager")
    assert http.get("/auth/users", headers=manager).status_code == 403
