"""The browser walk has a tenant of its own (ADR 0033): the public guests, who sign in as
``demo/...``, can neither see nor change its story, so a visitor can't break the walk (issue #66).

Tenants are the platform's isolation boundary, so this is tested at the API with two real tenants,
and the workflow file is checked for the things that keep the walk inside its own."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from ai_platform_auth import Role
from ai_platform_auth.models import Tenant
from claims_onboarding.app import create_app
from claims_onboarding.demo_story import seed_story
from claims_onboarding.ingestion.pipeline import Ingestion
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, PASSWORD, make_user

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github" / "workflows" / "ui-walk.yml"


@pytest.fixture
def two_tenants(session: Session, ingestion: Ingestion) -> tuple[Tenant, Tenant]:
    """The public demo tenant (guests only, no story) and the walk's tenant (story, smoke users)."""
    demo = Tenant(id=uuid.uuid4(), slug="demo", name="Demo Tenant (synthetic)")
    walk = Tenant(id=uuid.uuid4(), slug="walk", name="Walk Tenant (synthetic)")
    session.add_all([demo, walk])
    session.flush()
    for name, role in (("analyst", Role.ANALYST), ("manager", Role.MANAGER)):
        make_user(session, demo, name, role)  # the public guests
    for name, role in (("demo-admin", Role.ADMIN), ("demo-analyst", Role.ANALYST),
                       ("demo-reviewer", Role.ANALYST), ("smoke-analyst", Role.ANALYST),
                       ("smoke-manager", Role.MANAGER)):  # fmt: skip
        make_user(session, walk, name, role)
    seed_story(session, ingestion, tenant_slug="walk")
    session.commit()
    return demo, walk


@pytest.fixture
def http(two_tenants: tuple[Tenant, Tenant], ingestion: Ingestion,
         session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch,
         ) -> Iterator[TestClient]:  # fmt: skip
    from ai_platform_gateway import hooks, set_gateway, set_guard
    from ai_platform_observability.recorder import unregister_recorders
    from ai_platform_observability.redaction import set_content_redactor

    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    saved = list(hooks.on_call_complete)
    with TestClient(create_app(session_factory, ingestion=ingestion)) as c:
        yield c
    unregister_recorders()
    hooks.on_call_complete[:] = saved
    set_guard(None)
    set_gateway(None)
    set_content_redactor(None)


def _login(c: TestClient, tenant: str, username: str) -> dict[str, str]:
    r = c.post("/auth/login", data={"username": f"{tenant}/{username}", "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_the_walk_sees_its_story_and_a_guest_sees_none_of_it(http: TestClient) -> None:
    walk = _login(http, "walk", "smoke-analyst")
    walk_files = http.get("/files", headers=walk).json()
    assert (
        len(walk_files) == 7
    )  # clients 2, 12 and 5, and client 7's four files (the exception waits)
    assert http.get("/recurring/exceptions", headers=walk).json()["count"] == 1  # Bluewater's

    guest = _login(http, "demo", "analyst")
    assert http.get("/files", headers=guest).json() == []
    assert http.get("/recurring/exceptions", headers=guest).json()["count"] == 0
    assert http.get("/clients", headers=guest).json() == []


def test_a_guest_cannot_change_the_walks_files(http: TestClient) -> None:
    walk = _login(http, "walk", "smoke-analyst")
    bluewater = next(c for c in http.get("/clients", headers=walk).json() if c["code"] == "BWB")
    exception = next(
        f for f in http.get("/files", headers=walk).json()
        if f["client_id"] == bluewater["id"] and f["filename"].startswith("week3")
    )  # fmt: skip
    before = exception["status"]  # masked or further on, depending on whether the models are there
    guest = _login(http, "demo", "analyst")
    fid = exception["id"]
    assert http.get(f"/files/{fid}", headers=guest).status_code == 404
    assert http.post(f"/files/{fid}/suggestions", headers=guest,
                     json={"alias": "gemini-35-flash-lite"}).status_code == 404  # fmt: skip
    assert http.post(f"/files/{fid}/rules/run", headers=guest).status_code == 404
    # and nothing moved
    again = next(f for f in http.get("/files", headers=walk).json() if f["id"] == fid)
    assert again["status"] == before


# ---- the workflow keeps the walk in its own tenant -----------------------------------------------


def _walk_job() -> dict[str, object]:
    return dict(yaml.safe_load(WORKFLOW.read_text("utf-8"))["jobs"]["walk"])


def test_every_step_of_the_walk_job_runs_against_the_walk_tenant() -> None:
    job = _walk_job()
    assert job["env"]["DEMO_TENANT_SLUG"] == "walk"  # type: ignore[index]  # job-wide: scripts follow it
    for step in job["steps"]:  # type: ignore[attr-defined]
        assert "DEMO_TENANT_SLUG" not in step.get("env", {}), step.get(
            "name"
        )  # no step overrides it


def test_the_walk_signs_in_as_walk_users_and_never_as_a_public_guest() -> None:
    text = WORKFLOW.read_text("utf-8")
    steps = {s.get("name"): s for s in _walk_job()["steps"]}  # type: ignore[attr-defined]
    env = steps["Walk the story in a browser"]["env"]
    assert env["E2E_ANALYST"] == "walk/smoke-analyst" and env["E2E_MANAGER"] == "walk/smoke-manager"
    assert "demo/" not in text.replace("public demo", "").replace("`demo/...`", "")
    # the public guests' passwords are repository secrets; the walk job must not use them
    assert "secrets.DEMO_" not in text


def test_the_walk_cleans_only_its_own_tenant_and_never_reseeds_the_public_demo() -> None:
    text = WORKFLOW.read_text("utf-8")
    steps = {s.get("name"): s for s in _walk_job()["steps"]}  # type: ignore[attr-defined]
    cleanup = steps["Clean the walk tenant (owner role)"]
    assert cleanup["if"] == "always()" and "reset_demo.py" in cleanup["run"]
    build = steps["Build the walk tenant, its users and its story (owner role)"]
    scripts = [
        ln.strip().split("scripts/")[1].split()[0]
        for ln in build["run"].splitlines()
        if "scripts/" in ln
    ]
    assert scripts == ["seed_demo.py", "smoke_users.py", "seed_walkthrough.py"]
    # the old ending (reset the DEMO tenant, reseed its story) is gone: it would wipe visitors' work
    assert text.count("reset_demo.py") == 1 and text.count("seed_walkthrough.py") == 1
