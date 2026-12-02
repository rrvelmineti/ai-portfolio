"""The path gate decides what CI runs and whether a merge redeploys the live demo.

A docs-only or other-product change must not redeploy or reseed the demo; a core change must.
Real git repositories in a temp directory, and the shipped paths file and workflows.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("path_gate", ROOT / "scripts/path_gate.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["path_gate"] = module
    spec.loader.exec_module(module)
    return module


gate = _load()
LISTS = gate.parse_lists((ROOT / ".github/claims-paths.txt").read_text("utf-8"))


def _git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"}  # fmt: skip
    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True, text=True, check=True, env=env,
    )  # fmt: skip
    return done.stdout.strip()


_COUNTER = iter(range(10_000))


def _commit(repo: Path, *paths: str) -> str:
    """Commit a new version of each path (real paths, content unique per call)."""
    for rel in paths:
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{rel} {next(_COUNTER)}\n", "utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "c")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    _commit(tmp_path, "README.md")
    return tmp_path


def _decide(repo: Path, name: str, **kwargs: Any) -> Any:
    return gate.decide(repo, LISTS[name], **kwargs)


# ---- the deploy decision


def test_a_docs_only_change_does_not_deploy(repo: Path) -> None:
    base = _commit(repo, "docs/integration-checks.md")
    _commit(repo, "docs/CHANGELOG.md")
    d = _decide(repo, "deploy", base=base)
    assert d.changed is False and d.matched == ()


def test_another_products_change_does_not_deploy(repo: Path) -> None:
    base = _commit(repo, "docs/x.md")
    _commit(repo, "products/query-desk/src/app.py")
    assert _decide(repo, "deploy", base=base).changed is False


@pytest.mark.parametrize("path", [
    "core/gateway/src/x.py", "products/claims-onboarding/src/x.py", "Dockerfile",
    "render.yaml", "uv.lock", "pyproject.toml", ".github/workflows/deploy.yml",
    ".github/workflows/ui-walk.yml", "scripts/seed_walkthrough.py",
    "docs/independent-names-results.json",
])  # fmt: skip
def test_a_change_to_what_the_demo_is_built_from_deploys(repo: Path, path: str) -> None:
    base = _commit(repo, "docs/x.md")
    _commit(repo, path)
    d = _decide(repo, "deploy", base=base)
    assert d.changed is True and d.matched


def test_core_always_deploys_and_tests_claims(repo: Path) -> None:
    base = _commit(repo, "docs/x.md")
    _commit(repo, "core/auth/src/ai_platform_auth/audit.py")
    assert _decide(repo, "deploy", base=base).changed is True
    assert _decide(repo, "ci", base=base).changed is True


def test_scripts_the_deploy_does_not_run_do_not_redeploy_but_do_test(repo: Path) -> None:
    base = _commit(repo, "docs/x.md")
    _commit(repo, "scripts/integration_checks.py")
    assert _decide(repo, "deploy", base=base).changed is False
    assert _decide(repo, "ci", base=base).changed is True


# ---- the base commit


def test_the_base_is_the_last_deployed_commit_not_the_parent(repo: Path) -> None:
    """Claims code broke CI on A and was never deployed; a docs-only B must still deploy it
    (and CI must still run the claims tests on B)."""
    _git(repo, "update-ref", "refs/remotes/origin/deploy", "HEAD")
    _commit(repo, "products/claims-onboarding/src/x.py")
    docs_only = _commit(repo, "docs/integration-checks.md")
    parent_only = _decide(repo, "deploy", base=docs_only + "~1")
    assert parent_only.changed is False  # the trap: judged by the parent alone
    d = _decide(repo, "deploy", base_branch="deploy")
    assert d.changed is True and "last deployed commit" in d.reason
    assert _decide(repo, "ci", base_branch="deploy").changed is True


def test_after_a_deploy_a_docs_only_change_is_skipped(repo: Path) -> None:
    _commit(repo, "core/x.py")
    _git(repo, "update-ref", "refs/remotes/origin/deploy", "HEAD")
    _commit(repo, "docs/x.md")
    assert _decide(repo, "deploy", base_branch="deploy").changed is False


@pytest.mark.parametrize("kwargs", [
    {}, {"base": "0" * 40}, {"base": "f" * 40}, {"base_branch": "deploy"},
    {"base_branch": "deploy", "fallback": "0" * 40},
])  # fmt: skip
def test_an_unknown_base_fails_open(repo: Path, kwargs: dict[str, str]) -> None:
    _commit(repo, "docs/x.md")
    d = _decide(repo, "deploy", **kwargs)
    assert d.changed is True and "assume changed" in d.reason


def test_the_fallback_is_used_when_there_is_no_deploy_branch(repo: Path) -> None:
    base = _commit(repo, "docs/x.md")
    _commit(repo, "docs/y.md")
    d = _decide(repo, "deploy", base_branch="deploy", fallback=base)
    assert d.changed is False and "fallback" in d.reason


def test_a_pull_request_is_compared_from_its_merge_base(repo: Path) -> None:
    fork = _commit(repo, "docs/x.md")
    _git(repo, "checkout", "-q", "-b", "feature")
    head = _commit(repo, "docs/y.md")
    _git(repo, "checkout", "-q", "main")
    main = _commit(repo, "core/z.py")  # main moved on: not this PR's change
    d = _decide(repo, "ci", base=main, head=head, merge_base=True)
    assert d.changed is False  # the PR only changed a doc
    assert fork != main


# ---- the list file and the CLI


def test_patterns_and_includes() -> None:
    assert gate.matches("core/a/b.py", "core/**") and not gate.matches("corex/a", "core/**")
    assert gate.matches("docs/independent-names-results.md", "docs/independent-names-results.*")
    assert not gate.matches("docs/other.md", "docs/independent-names-results.*")
    assert set(LISTS["deploy"]) <= set(LISTS["ci"])  # @deploy is included
    with pytest.raises(ValueError):
        gate.parse_lists("core/**")


def test_docs_are_on_neither_list() -> None:
    docs = ["docs/CHANGELOG.md", "docs/plan.md", "docs/integration-checks.md",
            "docs/decisions/0001-x.md", "docs/backup-and-restore.md"]  # fmt: skip
    for name in ("deploy", "ci"):
        assert gate.relevant(docs, LISTS[name]) == ()


def test_every_dockerfile_input_outside_core_and_the_product_is_on_the_deploy_list() -> None:
    """A new root file copied into the image must be added to the list, or editing it would
    not redeploy."""
    import re

    copied = set()
    for line in (ROOT / "Dockerfile").read_text("utf-8").splitlines():
        if line.startswith("COPY") and "--from" not in line:
            copied.update(re.findall(r"(?<!\S)(docs/[\w./*-]+|scripts/[\w./*-]+)", line))
    for rel in sorted(copied):
        if rel.endswith("/"):
            continue
        assert gate.relevant([rel], LISTS["deploy"]), f"{rel} is copied into the image"


def test_the_cli_writes_the_github_output(repo: Path, tmp_path: Path,
                                          monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    base = _commit(repo, "docs/x.md")
    _commit(repo, "docs/y.md")
    (repo / ".github").mkdir()
    (repo / ".github/claims-paths.txt").write_text("[deploy]\ncore/**\n", "utf-8")
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert gate.main(["--repo", str(repo), "--list", "deploy", "--base", base]) == 0
    assert out.read_text("utf-8") == "changed=false\n"
    assert gate.main(["--repo", str(repo), "--list", "nope"]) == 2


# ---- the workflows use the gate


def _wf(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / f".github/workflows/{name}").read_text("utf-8"))
    loaded["on"] = loaded.pop(True, loaded.get("on"))  # YAML reads a bare `on` as True
    return dict(loaded)


def test_deploy_runs_only_after_the_path_check() -> None:
    jobs = _wf("deploy.yml")["jobs"]
    assert jobs["deploy"]["needs"] == "changes"
    assert "outputs.deploy == 'true'" in jobs["deploy"]["if"]
    assert "!inputs.dry_run" in jobs["deploy"]["if"]
    assert "workflow_dispatch" in jobs["deploy"]["if"]  # a manual run is the override
    assert "path_gate.py --list deploy --base-branch deploy" in str(jobs["changes"]["steps"])
    assert "dry_run" in _wf("deploy.yml")["on"]["workflow_dispatch"]["inputs"]


def test_the_ui_walk_needs_a_successful_deploy_job() -> None:
    jobs = _wf("ui-walk.yml")["jobs"]
    assert jobs["walk"]["needs"] == "deployed"
    assert jobs["walk"]["if"] == "needs.deployed.outputs.walk == 'true'"
    step = str(jobs["deployed"]["steps"])
    assert 'select(.name == "deploy")' in step and "workflow_dispatch" in step
    assert _wf("ui-walk.yml")["permissions"]["actions"] == "read"


def test_ci_keeps_one_always_on_lint_gate_and_gates_the_rest() -> None:
    jobs = _wf("ci.yml")["jobs"]
    assert "if" not in jobs["lint"] and "needs" not in jobs["lint"]
    steps = " ".join(str(s.get("run", "")) for s in jobs["lint"]["steps"])
    assert "ruff check" in steps and "ruff format --check" in steps and "mypy" in steps
    for name in ("lint-and-test", "browsers", "image"):
        assert jobs[name]["if"] == "needs.changes.outputs.claims == 'true'", name
        assert "changes" in str(jobs[name]["needs"])
    assert jobs["terraform"]["if"] == "needs.changes.outputs.infra == 'true'"
    matrix_steps = " ".join(str(s.get("run", "")) for s in jobs["lint-and-test"]["steps"])
    assert "ruff" not in matrix_steps and "mypy" not in matrix_steps  # linted once, in `lint`


def test_a_core_change_reaches_every_gated_ci_job() -> None:
    """core/** is on the ci list, and the jobs hang off the same `claims` output."""
    assert gate.relevant(["core/gateway/src/x.py"], LISTS["ci"])
    assert gate.relevant(["core/gateway/src/x.py"], LISTS["deploy"])
