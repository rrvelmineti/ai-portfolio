"""The live smoke walk (scripts/smoke_story.py), run in-process against the seeded story.

The script talks plain HTTP to a deployed URL. Here its transport is swapped for the test
client, so CI walks the same steps the deploy workflow walks on the live site: if a screen's
API changes, this fails before a deploy does."""

from __future__ import annotations

import importlib.util
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from ai_platform_auth import Role
from ai_platform_auth.models import Tenant
from claims_onboarding.app import create_app
from claims_onboarding.demo_story import seed_story
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.mapping.embed import set_embedder
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, PASSWORD, make_user
from .mapping_fakes import FakeEmbedder

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "smoke_story.py"
# the script is loaded by path, so its attributes aren't known to the type checker
ModuleType = Any
GUESTS = ("demo-analyst", "demo-viewer", "demo-reviewer", "demo-manager")


@pytest.fixture
def smoke() -> Iterator[ModuleType]:
    spec = importlib.util.spec_from_file_location("smoke_story", SCRIPT)
    assert spec is not None and spec.loader is not None
    module: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module
    module.TRANSPORT = None


@pytest.fixture
def walk_app(
    ingestion: Ingestion,
    session_factory: sessionmaker[Session],
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    from ai_platform_gateway import hooks, set_gateway, set_guard
    from ai_platform_observability.recorder import unregister_recorders
    from ai_platform_observability.redaction import set_content_redactor

    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("RECURRING_AUTO_ACCEPT_TENANTS", "demo")  # the live demo's setting
    tenant = Tenant(id=uuid.uuid4(), slug="demo", name="Demo Tenant (synthetic)")
    session.add(tenant)
    session.flush()
    for name, role in (("demo-admin", Role.ADMIN), ("demo-analyst", Role.ANALYST),
                       ("demo-reviewer", Role.ANALYST), ("demo-viewer", Role.VIEWER),
                       ("demo-manager", Role.MANAGER)):  # fmt: skip
        make_user(session, tenant, name, role)
    set_embedder(FakeEmbedder())
    seed_story(session, ingestion)
    session.commit()
    saved = list(hooks.on_call_complete)
    with TestClient(create_app(session_factory, ingestion=ingestion)) as client:
        yield client
    unregister_recorders()
    hooks.on_call_complete[:] = saved
    set_guard(None)
    set_gateway(None)
    set_content_redactor(None)
    set_embedder(None)


def _transport(client: TestClient) -> Callable[..., tuple[int, bytes]]:
    def send(method: str, path: str, headers: dict[str, str], data: bytes | None) -> Any:  # noqa: ANN401
        r = client.request(method, path, headers=headers, content=data)
        return r.status_code, r.content

    return send


def test_the_write_walk_passes_including_the_letter_approval(
    smoke: ModuleType, walk_app: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    smoke.TRANSPORT = _transport(walk_app)
    guests = {f"demo/{name}": PASSWORD for name in GUESTS}
    walk = smoke.Walk()
    smoke.read_only("http://test", walk, guests)
    smoke.full("http://test", walk, guests)
    out = capsys.readouterr().out
    assert walk.failed == 0, out
    for step in ("new client: upload", "issue letter: draft, edit, approve", "resubmission: upload",
                 "sign-off by the guest manager", "recurring exception: analyst approves",
                 "recurring: a clean file is auto-accepted"):  # fmt: skip
        assert f"ok    {step}" in out, out
    assert "approved by the manager, file issues_sent" in out
    assert "fixed" in out and "still open" in out  # the comparison was read


def test_the_walk_fails_when_the_manager_guest_is_missing(
    smoke: ModuleType, walk_app: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    smoke.TRANSPORT = _transport(walk_app)
    guests = {f"demo/{name}": PASSWORD for name in GUESTS if name != "demo-manager"}
    walk = smoke.Walk()
    smoke.full("http://test", walk, guests)
    assert walk.failed == 1 and "no demo-manager guest" in capsys.readouterr().out


def test_the_exception_step_works_when_the_seeded_file_has_no_suggestions(
    smoke: ModuleType, walk_app: TestClient, session: Session, capsys: pytest.CaptureFixture[str]
) -> None:
    """On the hosted demo the story is seeded with no model, so the exception file can have
    no suggestion run and no mapping for its new column, and sit at ``masked`` (the first live
    write walk failed on exactly this). The step must settle the column from the file itself."""
    from claims_onboarding.models import (
        ClaimsFile,
        ColumnMapping,
        FileStatus,
        MappingRun,
        RecurringCheck,
    )
    from sqlalchemy import delete, select

    waiting = session.scalar(
        select(ClaimsFile).join(RecurringCheck, RecurringCheck.file_id == ClaimsFile.id)
        .where(RecurringCheck.outcome == "exception"))  # fmt: skip
    assert waiting is not None
    session.execute(delete(MappingRun).where(MappingRun.file_id == waiting.id))
    session.execute(delete(ColumnMapping).where(ColumnMapping.file_id == waiting.id,
                                                ColumnMapping.status != "approved"))  # fmt: skip
    waiting.status = FileStatus.MASKED
    session.commit()
    smoke.TRANSPORT = _transport(walk_app)
    guests = {f"demo/{name}": PASSWORD for name in GUESTS}
    walk = smoke.Walk()
    smoke.full("http://test", walk, guests)
    out = capsys.readouterr().out
    assert walk.failed == 0, out
    assert "ok    recurring exception: analyst approves, manager accepts" in out
