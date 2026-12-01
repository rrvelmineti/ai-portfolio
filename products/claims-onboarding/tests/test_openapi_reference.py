"""docs/openapi.json is the API reference: it must match the app, and the README links it."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
from claims_onboarding.app import create_app
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET

ROOT = Path(__file__).resolve().parents[3]
REFERENCE = ROOT / "docs" / "openapi.json"


def _script() -> Any:  # noqa: ANN401 - the export script, loaded from its path
    spec = importlib.util.spec_from_file_location(
        "export_openapi", ROOT / "scripts/export_openapi.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_committed_reference_matches_the_app(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    live = create_app(session_factory).openapi()
    committed = json.loads(REFERENCE.read_text("utf-8"))
    assert json.loads(json.dumps(live)) == committed, (
        "docs/openapi.json is out of date: run `uv run python scripts/export_openapi.py`"
    )


def test_the_export_script_writes_exactly_what_the_test_compares() -> None:
    script = _script()
    assert script.render(script.build_schema()) == REFERENCE.read_text("utf-8")
    assert script.main(["--check"]) == 0


def test_the_reference_has_the_routes_the_screens_use_and_the_readme_links_it() -> None:
    paths = json.loads(REFERENCE.read_text("utf-8"))["paths"]
    for needed in ("/files", "/clients", "/usage/ai", "/recurring/exceptions", "/auth/renew",
                   "/files/{file_id}/suggestions"):  # fmt: skip
        assert needed in paths, needed
    readme = (ROOT / "README.md").read_text("utf-8")
    assert "(docs/openapi.json)" in readme and "API reference" in readme
