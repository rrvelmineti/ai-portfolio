"""Public-demo limits in the claims app (ADR 0023): a guest creates only a few clients a day, and
the screens can ask what AI is left before they press a button."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from ai_platform_auth import Role
from ai_platform_demo.usage import UsageCaps, metadata, reserve_ai_call
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

from .conftest import Org, make_user
from .test_api import _restore_platform_globals, client, h  # noqa: F401 - fixtures

__all__ = ["_restore_platform_globals", "client"]


@pytest.fixture
def demo_tables(connection: Connection) -> Iterator[None]:
    """The demo's usage table, inside the test's transaction (rolled back with it)."""
    connection.execute(text('CREATE SCHEMA IF NOT EXISTS "demo"'))
    metadata.create_all(connection, checkfirst=True)
    yield


def test_a_guest_can_create_only_a_few_clients_a_day(
    client: TestClient,
    session: Session,
    org_a: Org,
    demo_tables: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEMO_AI_CAPS", "true")
    monkeypatch.setenv("DEMO_CLIENT_GUEST_DAILY_CAP", "2")
    guest = make_user(session, org_a.tenant, "demo-analyst", Role.ANALYST)
    session.commit()
    headers = h(client, org_a, guest)
    for code in ("G1", "G2"):
        made = client.post(
            "/clients", headers=headers, json={"code": code, "name": f"Guest {code}"}
        )
        assert made.status_code == 201, made.text
    third = client.post("/clients", headers=headers, json={"code": "G3", "name": "One too many"})
    assert third.status_code == 429
    body = third.json()
    assert "clients" in body["detail"] and body["resets_at"] and "Retry-After" in third.headers
    codes = [c["code"] for c in client.get("/clients", headers=headers).json()]
    assert sorted(codes) == ["G1", "G2"]  # the refused one was not created

    # an ordinary analyst (not a public guest) is not limited by it
    analyst = h(client, org_a, org_a.analyst)
    for code in ("A1", "A2", "A3"):
        assert client.post("/clients", headers=analyst,
                           json={"code": code, "name": code}).status_code == 201  # fmt: skip


def test_no_client_cap_when_the_demo_caps_are_off(
    client: TestClient,
    session: Session,
    org_a: Org,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DEMO_AI_CAPS", raising=False)
    guest = make_user(session, org_a.tenant, "demo-viewer-x", Role.ANALYST)
    make_user(session, org_a.tenant, "demo-analyst", Role.ANALYST)
    session.commit()
    headers = h(client, org_a, guest)
    for n in range(7):
        assert client.post("/clients", headers=headers,
                           json={"code": f"L{n}", "name": "L"}).status_code == 201  # fmt: skip


def test_the_screens_can_ask_what_ai_is_left(
    client: TestClient,
    session: Session,
    org_a: Org,
    demo_tables: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    viewer = h(client, org_a, org_a.viewer)
    monkeypatch.delenv("DEMO_AI_CAPS", raising=False)
    assert client.get("/usage/ai", headers=viewer).json() == {"enabled": False}
    assert client.get("/usage/ai").status_code == 401

    monkeypatch.setenv("DEMO_AI_CAPS", "true")
    monkeypatch.setenv("DEMO_AI_GUEST_DAILY_CAP", "3")
    first = client.get("/usage/ai", headers=viewer).json()
    assert first["enabled"] is True and first["remaining"] == 3 and first["exhausted"] is False
    assert first["binding"] == "guest_daily" and first["resets_at"].endswith("+00:00")
    again = client.get("/usage/ai", headers=viewer).json()
    assert again["remaining"] == 3  # looking counts nothing
    caps = UsageCaps.from_env()
    for _ in range(3):
        reserve_ai_call(session, org_a.viewer.id, caps)
    session.commit()
    spent = client.get("/usage/ai", headers=viewer).json()
    assert spent["remaining"] == 0 and spent["exhausted"] is True
