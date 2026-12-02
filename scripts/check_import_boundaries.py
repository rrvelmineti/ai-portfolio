"""Fail when code crosses a product boundary (ADR 0029).

    python scripts/check_import_boundaries.py [--root .]

Rules, checked on every ``.py`` file and every ``pyproject.toml``:

- a product imports ``core`` and itself, never another product;
- ``core`` imports no product.

A product's importable packages are the directories under ``products/<name>/src/``. Reading
another product's files (a test that opens a Render config, say) is not an import and is not
checked. Standard library only, so the lint job can run it before installing anything.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
import tomllib
from collections.abc import Iterable, Sequence
from pathlib import Path


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def product_packages(root: Path) -> dict[str, str]:
    """Import name -> product folder name, for every product with a ``src`` directory."""
    owners: dict[str, str] = {}
    for product in sorted((root / "products").glob("*/")):
        src = product / "src"
        if src.is_dir():
            for pkg in src.iterdir():
                if pkg.is_dir() and not pkg.name.startswith((".", "_")):
                    owners[pkg.name] = product.name
    return owners


def product_distributions(root: Path) -> dict[str, str]:
    """Distribution name (normalised) -> product folder name, from each product's pyproject."""
    owners: dict[str, str] = {}
    for pyproject in sorted((root / "products").glob("*/pyproject.toml")):
        data = tomllib.loads(pyproject.read_text("utf-8"))
        name = data.get("project", {}).get("name")
        if name:
            owners[_norm(name)] = pyproject.parent.name
    return owners


def imported_roots(source: str) -> Iterable[str]:
    """Top-level module names a file imports (absolute imports only)."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module.split(".")[0]


def _zone(path: Path, root: Path) -> str | None:
    """``core`` or the product folder name a file belongs to, else None."""
    parts = path.relative_to(root).parts
    if parts[0] == "core":
        return "core"
    if parts[0] == "products" and len(parts) > 2:
        return parts[1]
    return None


def _requirement_name(requirement: str) -> str:
    return _norm(re.split(r"[\s\[<>=!~;@(]", requirement.strip(), maxsplit=1)[0])


def check(root: Path) -> list[str]:
    packages = product_packages(root)
    dists = product_distributions(root)
    problems: list[str] = []
    for path in sorted(root.glob("core/**/*.py")) + sorted(root.glob("products/*/**/*.py")):
        if any(p in {".venv", "node_modules", "__pycache__"} for p in path.parts):
            continue
        zone = _zone(path, root)
        if zone is None:
            continue
        try:
            roots = set(imported_roots(path.read_text("utf-8")))
        except SyntaxError as exc:
            problems.append(f"{path.relative_to(root)}: cannot parse ({exc.msg})")
            continue
        for name in sorted(roots & packages.keys()):
            owner = packages[name]
            if zone == "core":
                problems.append(
                    f"{path.relative_to(root)}: core imports product '{owner}' ({name})"
                )
            elif owner != zone:
                problems.append(
                    f"{path.relative_to(root)}: product '{zone}' imports product '{owner}' ({name})"
                )
    for pyproject in sorted(root.glob("core/*/pyproject.toml")) + sorted(
        root.glob("products/*/pyproject.toml")
    ):
        pyproject_zone = _zone(pyproject, root)
        data = tomllib.loads(pyproject.read_text("utf-8"))
        for requirement in data.get("project", {}).get("dependencies", []):
            dep_owner = dists.get(_requirement_name(requirement))
            if dep_owner is not None and (pyproject_zone == "core" or dep_owner != pyproject_zone):
                who = "core" if pyproject_zone == "core" else f"product '{pyproject_zone}'"
                problems.append(
                    f"{pyproject.relative_to(root)}: {who} depends on product '{dep_owner}'"
                )
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    problems = check(args.root)
    for line in problems:
        print(line)
    if problems:
        print(f"{len(problems)} import-boundary violation(s): products import only core (ADR 0029)")
        return 1
    n = len(product_packages(args.root))
    print(f"import boundaries ok ({n} product package(s) checked)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
