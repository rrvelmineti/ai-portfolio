"""Security headers and a strict CSP (QA, ADR 0026): every screen and every API response carries
them, no screen has inline script or style, and the interactive docs are off on the hosted demo."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from claims_onboarding.app import create_app
from claims_onboarding.security import (
    API_CSP,
    HSTS,
    PERMISSIONS_POLICY,
    UI_CSP,
    is_screen,
)
from claims_onboarding.ui import PAGES, STATIC
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, PASSWORD, Org
from .test_ui_e2e import browser, e2e_factory, target  # noqa: F401 - the in-process live server

__all__ = ["browser", "e2e_factory", "target"]
SRC = Path(__file__).resolve().parents[1] / "src" / "claims_onboarding"
COMMON = {
    "Strict-Transport-Security": HSTS,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": PERMISSIONS_POLICY,
}


@pytest.fixture
def http(
    ingestion: Any,  # noqa: ANN401
    session_factory: sessionmaker[Session],
    session: Session,
    org_a: Org,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    session.commit()
    with TestClient(create_app(session_factory, ingestion=ingestion)) as c:
        yield c


def _directives(csp: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for part in csp.split(";"):
        name, *values = part.split()
        out[name] = values
    return out


def _common(r: Any, where: str) -> None:  # noqa: ANN401
    for name, value in COMMON.items():
        assert r.headers.get(name) == value, f"{where}: {name}"
    assert r.headers.get("Content-Security-Policy"), f"{where}: CSP"


def test_the_screen_csp_is_strict() -> None:
    d = _directives(UI_CSP)
    assert d["script-src"] == ["'self'"] and d["frame-ancestors"] == ["'none'"]
    assert d["object-src"] == ["'none'"] and d["base-uri"] == ["'self'"]
    assert d["default-src"] == ["'none'"] and d["style-src"] == ["'self'"]
    assert "unsafe-inline" not in UI_CSP and "unsafe-eval" not in UI_CSP
    assert "unsafe-inline" not in API_CSP and "'none'" in _directives(API_CSP)["default-src"]


@pytest.mark.parametrize("path", sorted(PAGES))
def test_every_screen_has_the_full_header_set(http: TestClient, path: str) -> None:
    r = http.get(path)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    _common(r, path)
    assert r.headers["Content-Security-Policy"] == UI_CSP, path


def test_static_files_and_the_public_json_have_the_api_set(http: TestClient) -> None:
    for name in STATIC:
        r = http.get(f"/ui/static/{name}")
        assert r.status_code == 200, name
        _common(r, name)
    for path in ("/ui/summary", "/ui/guests", "/healthz", "/readyz", "/openapi.json"):
        r = http.get(path)
        assert r.status_code == 200, path
        _common(r, path)
        assert r.headers["Content-Security-Policy"] == API_CSP, path


def test_errors_and_every_get_route_carry_the_headers(http: TestClient, org_a: Org) -> None:
    login = http.post(
        "/auth/login",
        data={"username": f"{org_a.tenant.slug}/{org_a.analyst.username}", "password": PASSWORD},
    )
    assert login.status_code == 200
    token = {"Authorization": f"Bearer {login.json()['access_token']}"}
    errors = [
        http.get("/auth/me"),  # 401
        http.get("/no/such/route"),  # 404
        http.post("/auth/login", data={}),  # 422
        http.delete("/healthz"),  # 405
        http.get("/files/not-a-uuid", headers=token),  # 422 on a path parameter
    ]
    assert [r.status_code for r in errors] == [401, 404, 422, 405, 422]
    for r in errors:
        _common(r, f"{r.request.method} {r.request.url.path} -> {r.status_code}")
    paths = [p for p, ops in http.get("/openapi.json").json()["paths"].items()
             if "get" in ops and "{" not in p]  # fmt: skip
    assert len(paths) > 15
    for path in paths:
        for headers in ({}, token):  # signed out and signed in
            r = http.get(path, headers=headers)
            _common(r, f"GET {path} -> {r.status_code}")
    # the letter is a document in its own right and keeps its own, equally strict, CSP
    assert is_screen("/ui/clients") and not is_screen("/ui/static/app.js")
    assert not is_screen("/ui/summary") and not is_screen("/files")


def test_the_interactive_docs_are_off_on_the_hosted_demo_and_on_locally(
    session_factory: sessionmaker[Session],
    ingestion: Any,  # noqa: ANN401
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    with TestClient(create_app(session_factory, ingestion=ingestion)) as local:
        assert local.get("/docs").status_code == 200 and local.get("/redoc").status_code == 200
        assert (
            "Content-Security-Policy" not in local.get("/docs").headers
        )  # CDN scripts, local only
        _common_without_csp = local.get("/docs")
        assert _common_without_csp.headers["X-Content-Type-Options"] == "nosniff"
    monkeypatch.setenv("APP_ENV", "demo")
    with TestClient(create_app(session_factory, ingestion=ingestion)) as demo:
        assert demo.get("/docs").status_code == 404 and demo.get("/redoc").status_code == 404
        assert demo.get("/openapi.json").status_code == 200  # the schema stays; docs/openapi.json


def test_no_screen_has_inline_script_inline_style_or_an_event_handler() -> None:
    for page in PAGES.values():
        html = (SRC / page).read_text("utf-8")
        assert not re.search(r"<script(?![^>]*\bsrc=)", html), f"{page}: inline script"
        assert not re.search(r"<style\b", html), f"{page}: <style> block"
        assert not re.search(r"\sstyle\s*=", html), f"{page}: style attribute"
        assert not re.search(r"\son[a-z]+\s*=", html, re.I), f"{page}: inline event handler"
        assert not re.search(r"javascript:", html, re.I), f"{page}: javascript: URL"
    for script in (SRC / "static").glob("*.js"):
        js = script.read_text("utf-8")
        # markup built in script must not carry style attributes or handlers either
        assert not re.search(r"\sstyle\s*=\s*['\\\"]", js), f"{script.name}: style attribute"
        assert not re.search(r"\son[a-z]+\s*=\s*['\\\"]", js, re.I), f"{script.name}: handler"
        assert "eval(" not in js and "new Function" not in js, script.name
    assert all(name in STATIC for name in [f"{Path(p).stem}.js" for p in PAGES.values()])


# ----------------------------------------------- the post-deploy edge check (check_headers.py)


def _edge_script() -> Any:  # noqa: ANN401 - loaded from its path
    import importlib.util

    root = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location(
        "check_headers", root / "scripts/check_headers.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def demo_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "demo")  # as on Render: docs off


def test_the_edge_check_passes_against_the_app_configured_as_the_demo(
    demo_env: None,
    target: Any,  # noqa: ANN401
) -> None:
    script = _edge_script()
    assert script.main([target.base]) == 0


def test_the_edge_check_reports_a_missing_header_and_an_unsafe_csp() -> None:
    script = _edge_script()
    bare = script.Answer(200, {"content-security-policy": "script-src 'self' 'unsafe-inline'"})
    found = script.problems_for("/ui", bare, UI_CSP)
    assert any("strict-transport-security" in p for p in found)
    assert any("allows inline or eval" in p for p in found) and any("CSP is" in p for p in found)
    good = script.Answer(200, {**{k.lower(): v for k, v in COMMON.items()},
                               "content-security-policy": UI_CSP})  # fmt: skip
    assert script.problems_for("/ui", good, UI_CSP) == []
