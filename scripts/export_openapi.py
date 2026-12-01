"""Write the claims API's OpenAPI schema to ``docs/openapi.json`` (the API reference).

    uv run python scripts/export_openapi.py          # rewrite docs/openapi.json
    uv run python scripts/export_openapi.py --check  # exit 1 if it differs from the app

A test fails when the committed file drifts from the app, so the reference cannot go stale.
No database is touched: the schema is built from the routes alone.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "docs" / "openapi.json"


def build_schema() -> dict[str, Any]:
    """The schema of the app as served locally (the hosted demo only drops the /docs pages)."""
    os.environ.setdefault("JWT_SECRET", "x" * 48)  # a throwaway: nothing is signed here
    os.environ.pop("APP_ENV", None)
    from claims_onboarding.app import create_app

    app = create_app(sessionmaker(), run_migrations=False)  # no bind: never connects
    schema: dict[str, Any] = app.openapi()
    return schema


def render(schema: dict[str, Any]) -> str:
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--check", action="store_true", help="exit 1 if the file is stale")
    args = parser.parse_args(argv)
    text = render(build_schema())
    if args.check:
        if not TARGET.exists() or TARGET.read_text("utf-8") != text:
            print("docs/openapi.json is out of date: run scripts/export_openapi.py")  # noqa: T201
            return 1
        return 0
    TARGET.write_text(text, "utf-8")
    print(f"wrote {TARGET.relative_to(ROOT)} ({len(text)} bytes)")  # noqa: T201
    return 0


if __name__ == "__main__":
    sys.exit(main())
