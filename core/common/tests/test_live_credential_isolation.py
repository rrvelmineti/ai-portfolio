"""The repo-wide conftest strips live credentials from every test (see ``/conftest.py``).

Each case runs a small pytest session in a subprocess, with the credentials already in its
environment *before* it starts, using a copy of the real conftest. That is the situation that
caused the original incident (a real key in a developer's shell).
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT_CONFTEST = Path(__file__).resolve().parents[3] / "conftest.py"

# Shaped like real values, but not valid anywhere.
FAKE_LIVE_ENV = {
    "HUBSPOT_TOKEN": "pat-na1-" + "0123abcd-4567-89ef-0123-456789abcdef",
    "HUBSPOT_TENANT": "demo",
    "SLACK_WEBHOOK_URL": "https://hooks.slack.com/services/T000/B000/" + "x" * 24,
    "GITHUB_DISPATCH_TOKEN": "ghp_" + "a" * 36,
    "GITHUB_DISPATCH_REPO": "example/repo",
    "GEMINI_API_KEY": "AIza" + "b" * 35,
    "GROQ_API_KEY": "gsk_" + "c" * 52,
    "ANTHROPIC_API_KEY": "sk-ant-" + "d" * 40,
    "OPENAI_API_KEY": "sk-" + "e" * 48,
    "AZURE_OPENAI_API_KEY": "f" * 32,
    "AWS_ACCESS_KEY_ID": "AKIA" + "G" * 16,
    "AWS_PROFILE": "someone",
    "LANGSMITH_API_KEY": "lsv2_" + "h" * 32,
}  # fmt: skip

INNER_TESTS = """
import os
import pytest
from conftest import LIVE_CREDENTIAL_NAMES, LIVE_CREDENTIAL_PREFIXES, live_credentials_in

def test_no_credential_is_visible() -> None:
    assert live_credentials_in(os.environ) == []
    assert os.environ.get("HUBSPOT_TOKEN") is None

def test_a_test_can_still_set_its_own_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUBSPOT_TOKEN", "set-by-the-test")
    assert os.environ["HUBSPOT_TOKEN"] == "set-by-the-test"

@pytest.mark.live
def test_a_live_test() -> None:
    print("LIVE-SEES:" + ",".join(live_credentials_in(os.environ)))
"""


def run_inner(tmp_path: Path, **extra: str) -> subprocess.CompletedProcess[str]:
    (tmp_path / "conftest.py").write_text(ROOT_CONFTEST.read_text("utf-8"), "utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers =\n    live: needs real services\n")
    (tmp_path / "test_inner.py").write_text(INNER_TESTS, "utf-8")
    env = {k: v for k, v in os.environ.items() if k != "RUN_LIVE"}
    env.update(FAKE_LIVE_ENV)
    env.update(extra)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-s", "-rs", "-p", "no:cacheprovider"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip


def test_a_real_looking_credential_set_before_the_run_is_gone_inside_every_test(
    tmp_path: Path,
) -> None:
    out = run_inner(tmp_path)
    assert "2 passed, 1 skipped" in out.stdout, out.stdout + out.stderr
    assert "RUN_LIVE=1" in out.stdout  # the live test says why it was skipped
    assert "LIVE-SEES" not in out.stdout  # and never ran
    assert FAKE_LIVE_ENV["HUBSPOT_TOKEN"] not in out.stdout + out.stderr


def test_a_live_test_runs_with_its_credentials_only_when_run_live_is_set(tmp_path: Path) -> None:
    out = run_inner(tmp_path, RUN_LIVE="1")
    # the two non-live tests still see nothing (they pass), and the live one keeps everything
    assert "3 passed" in out.stdout, out.stdout + out.stderr
    seen = out.stdout.split("LIVE-SEES:")[1].splitlines()[0].split(",")
    assert sorted(seen) == sorted(FAKE_LIVE_ENV), out.stdout
    assert FAKE_LIVE_ENV["HUBSPOT_TOKEN"] not in out.stdout  # names are printed, never values


def test_every_family_in_the_list_is_covered() -> None:
    spec = importlib.util.spec_from_file_location("repo_root_conftest", ROOT_CONFTEST)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.live_credentials_in(FAKE_LIVE_ENV) == sorted(FAKE_LIVE_ENV)
    assert module.live_credentials_in({"JWT_SECRET": "x", "DATABASE_URL": "y"}) == []
