"""``DEMO_TENANT_SLUG`` points the seed, the story and the reset at another tenant (CI's browser
walk uses ``walk``); unset, everything stays on ``demo``. Read at import, so each case runs in a
fresh interpreter."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

CODE = "from ai_platform_demo.seed import DEMO_TENANT; print(DEMO_TENANT)"


def _slug(value: str | None) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "DEMO_TENANT_SLUG"}
    if value is not None:
        env["DEMO_TENANT_SLUG"] = value
    return subprocess.run(  # noqa: S603 - a fixed command
        [sys.executable, "-I", "-c", CODE], env=env, capture_output=True, text=True, check=False
    )


def test_unset_means_the_public_demo_tenant() -> None:
    assert _slug(None).stdout.strip() == "demo"
    assert _slug("   ").stdout.strip() == "demo"


def test_a_valid_slug_is_used() -> None:
    assert _slug("walk").stdout.strip() == "walk"


@pytest.mark.parametrize("bad", ["Walk", "wa lk", "1walk", "walk;drop", "w", "x" * 40, "../demo"])
def test_a_malformed_slug_is_refused(bad: str) -> None:
    done = _slug(bad)
    assert done.returncode != 0 and "not a valid tenant slug" in done.stderr
