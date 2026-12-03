"""Products import only core, and core imports no product (ADR 0029)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_import_boundaries", ROOT / "scripts/check_import_boundaries.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_import_boundaries"] = module
    spec.loader.exec_module(module)
    return module


gate = _load()


def _tree(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")
    return root


BASE = {
    "products/alpha/src/alpha_app/__init__.py": "",
    "products/alpha/pyproject.toml": '[project]\nname = "alpha-app"\ndependencies = ["fastapi"]\n',
    "products/beta/src/beta_app/__init__.py": "",
    "products/beta/pyproject.toml": '[project]\nname = "beta-app"\ndependencies = []\n',
    "core/common/src/ai_platform_common/__init__.py": "",
}


def test_the_real_repository_is_clean() -> None:
    assert gate.check(ROOT) == []
    assert set(gate.product_packages(ROOT).values()) >= {"claims-onboarding", "rewards-advisor"}


def test_a_product_may_import_core_and_itself(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            **BASE,
            "products/alpha/src/alpha_app/a.py": (
                "import ai_platform_common\nfrom alpha_app import b\n"
            ),
            "products/alpha/tests/test_a.py": "from alpha_app.a import x\n",
        },
    )
    assert gate.check(root) == []


def test_a_product_importing_another_product_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path, {**BASE, "products/alpha/src/alpha_app/a.py": "import beta_app.x\n"})
    (problem,) = gate.check(root)
    assert "product 'alpha' imports product 'beta'" in problem


def test_a_tests_import_of_another_product_fails_too(tmp_path: Path) -> None:
    root = _tree(tmp_path, {**BASE, "products/alpha/tests/test_a.py": "from beta_app import y\n"})
    assert len(gate.check(root)) == 1


def test_core_importing_a_product_fails(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {**BASE, "core/common/tests/test_x.py": "def f() -> None:\n    import alpha_app\n"},
    )
    (problem,) = gate.check(root)
    assert "core imports product 'alpha'" in problem


def test_a_dependency_on_another_product_fails(tmp_path: Path) -> None:
    files = dict(BASE)
    files["products/alpha/pyproject.toml"] = (
        '[project]\nname = "alpha-app"\ndependencies = ["fastapi", "beta_app>=1"]\n'
    )
    (problem,) = gate.check(_tree(tmp_path, files))
    assert "depends on product 'beta'" in problem


def test_core_depending_on_a_product_fails(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            **BASE,
            "core/common/pyproject.toml": '[project]\nname = "c"\ndependencies = ["alpha-app"]\n',
        },
    )
    (problem,) = gate.check(root)
    assert "core depends on product 'alpha'" in problem


def test_relative_imports_and_unparseable_files(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {**BASE, "products/alpha/src/alpha_app/a.py": "from . import b\n",
         "products/alpha/src/alpha_app/bad.py": "def (:\n"},
    )  # fmt: skip
    (problem,) = gate.check(root)
    assert "cannot parse" in problem


def test_main_reports_and_sets_the_exit_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clean = _tree(tmp_path / "clean", BASE)
    assert gate.main(["--root", str(clean)]) == 0
    assert "import boundaries ok" in capsys.readouterr().out
    bad = _tree(
        tmp_path / "bad", {**BASE, "products/alpha/src/alpha_app/a.py": "import beta_app\n"}
    )
    assert gate.main(["--root", str(bad)]) == 1
    assert "violation" in capsys.readouterr().out
