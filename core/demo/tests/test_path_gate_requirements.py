"""The path gate compares what an image would install, not raw dependency files (ADR 0034).

A Rewards-only dependency (SciPy) must not redeploy the Claims demo; a change to a package Claims
installs must. Real git repositories in a temp directory with small lockfiles, plus the shipped
lockfile and path lists."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("path_gate_req", ROOT / "scripts/path_gate.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["path_gate_req"] = module
    spec.loader.exec_module(module)
    return module


gate = _load()
CLAIMS = gate.parse_lists((ROOT / ".github/claims-paths.txt").read_text("utf-8"))
REWARDS = gate.parse_lists((ROOT / "products/rewards-advisor/paths.txt").read_text("utf-8"))


# ---- a small lockfile builder --------------------------------------------------------------------


def _dep(name: str, **kw: str) -> str:
    extras = "".join(
        f", {k} = [{', '.join(repr(x).replace(chr(39), chr(34)) for x in v.split(','))}]"
        if k == "extra"
        else f', {k} = "{v}"'
        for k, v in kw.items()
    )
    return f'{{ name = "{name}"{extras} }}'


def _entry(
    name: str,
    version: str,
    deps: list[str],
    source: str = 'source = { registry = "https://pypi.org/simple" }',
    extra: str = "",
) -> str:
    body = f'[[package]]\nname = "{name}"\nversion = "{version}"\n{source}\n'
    if deps:
        body += "dependencies = [" + ", ".join(deps) + "]\n"
    if source.startswith("source = { registry"):
        body += f'sdist = {{ hash = "sha256:{name}-{version}" }}\n'
    return body + extra + "\n"


def make_lock(
    versions: dict[str, str] | None = None,
    *,
    rewards_extra: list[str] | None = None,
    claims_extra: list[str] | None = None,
    serve: str = "1",
    dev: str = "1",
) -> str:
    """Root ``ai-portfolio`` (claims-onboarding in its dependencies, ``serve`` and ``dev`` groups),
    members ``claims-onboarding`` and ``rewards-advisor``, and a few third-party packages."""
    v = {"fastapi": "1.0", "pydantic": "2.0", "paramiko": "4.0", "scipy": "1.0", "numpy": "2.0",
         "uvicorn": "0.5", "ruff": "0.8", **(versions or {})}  # fmt: skip
    root = _entry(
        "ai-portfolio",
        "0.1.0",
        [_dep("claims-onboarding")],
        'source = { virtual = "." }',
        "[package.dev-dependencies]\n"
        f"serve = [{_dep('uvicorn')}]\n"
        f"dev = [{_dep('ruff')}, {_dep('rewards-advisor')}]\n"
        f"# {serve} {dev}\n",
    )
    members = (
        _entry("claims-onboarding", "0.1.0",
               [_dep("fastapi"), _dep("pydantic"), _dep("paramiko"), *(claims_extra or [])],
               'source = { editable = "products/claims-onboarding" }')
        + _entry("rewards-advisor", "0.1.0",
                 [_dep("fastapi"), _dep("pydantic"), *(rewards_extra or [])],
                 'source = { editable = "products/rewards-advisor" }')
    )  # fmt: skip
    third = "".join(
        _entry(n, v[n], [_dep("numpy")] if n == "scipy" else [])
        for n in ("fastapi", "pydantic", "paramiko", "scipy", "numpy", "uvicorn", "ruff")
    )
    return "version = 1\n\n" + root + members + third


def _git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"}  # fmt: skip
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,  # noqa: S603, S607
                          text=True, check=True, env=env)  # fmt: skip
    return done.stdout.strip()


def _commit(repo: Path, files: dict[str, str]) -> str:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, "utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "c")
    return _git(repo, "rev-parse", "HEAD")


PYPROJECT = "[project]\nname = 'ai-portfolio'\n"


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    """A repository at the 'last deployed' commit; returns it and that commit."""
    _git(tmp_path, "init", "-q", "-b", "main")
    base = _commit(tmp_path, {"uv.lock": make_lock(), "pyproject.toml": PYPROJECT,
                              "README.md": "x"})  # fmt: skip
    return tmp_path, base


def _verdicts(repo: Path, base: str) -> tuple[Any, Any]:
    return (
        gate.decide(repo, CLAIMS["deploy"], base=base),
        gate.decide(repo, REWARDS["deploy"], base=base),
    )


# ---- the two cases that matter ---------------------------------------------------------------------


def test_a_rewards_only_dependency_skips_the_claims_deploy(repo: tuple[Path, str]) -> None:
    path, base = repo
    lock = make_lock(
        rewards_extra=[_dep("scipy")]
    )  # rewards-advisor now needs SciPy; Claims does not
    _commit(path, {"uv.lock": lock, "pyproject.toml": PYPROJECT + "# + a rewards dependency\n"})
    claims, rewards = _verdicts(path, base)
    assert claims.changed is False and claims.matched == ()
    assert "resolved requirements of ai-portfolio are unchanged" in claims.reason
    assert rewards.changed is True and set(rewards.matched) == {"uv.lock", "pyproject.toml"}
    assert "+scipy==1.0" in rewards.reason


def test_a_change_to_a_package_claims_uses_triggers_the_claims_deploy(
    repo: tuple[Path, str],
) -> None:
    path, base = repo
    _commit(
        path, {"uv.lock": make_lock({"paramiko": "4.1"})}
    )  # only claims-onboarding depends on it
    claims, rewards = _verdicts(path, base)
    assert claims.changed is True and claims.matched == ("uv.lock",)
    assert "paramiko==4.1" in claims.reason and "-paramiko==4.0" in claims.reason
    assert rewards.changed is False  # and the Rewards image does not install it


def test_a_package_both_products_share_triggers_both(repo: tuple[Path, str]) -> None:
    path, base = repo
    _commit(path, {"uv.lock": make_lock({"pydantic": "2.1"})})
    claims, rewards = _verdicts(path, base)
    assert claims.changed is True and rewards.changed is True


def test_a_new_dependency_added_to_claims_triggers_claims_not_rewards(
    repo: tuple[Path, str],
) -> None:
    path, base = repo
    _commit(path, {"uv.lock": make_lock(claims_extra=[_dep("scipy")])})
    claims, rewards = _verdicts(path, base)
    assert claims.changed is True and "+scipy==1.0" in claims.reason
    assert rewards.changed is False


# ---- what the image does and does not install --------------------------------------------------------


def test_the_serve_group_is_part_of_what_the_image_installs(repo: tuple[Path, str]) -> None:
    path, base = repo
    _commit(
        path, {"uv.lock": make_lock({"uvicorn": "0.6"})}
    )  # root `serve` group: the image builds with it
    assert _verdicts(path, base)[0].changed is True


def test_a_dev_only_dependency_does_not_redeploy_but_the_tests_still_run(
    repo: tuple[Path, str],
) -> None:
    path, base = repo
    _commit(path, {"uv.lock": make_lock({"ruff": "0.9"})})  # the `dev` group is not in the image
    claims, rewards = _verdicts(path, base)
    assert claims.changed is False and rewards.changed is False
    assert gate.decide(path, CLAIMS["ci"], base=base).changed is True  # CI reads the files whole
    assert gate.decide(path, REWARDS["ci"], base=base).changed is True


def test_a_pyproject_only_change_does_not_redeploy_either_product(repo: tuple[Path, str]) -> None:
    path, base = repo
    _commit(path, {"pyproject.toml": PYPROJECT + "[tool.ruff]\nline-length = 99\n"})
    claims, rewards = _verdicts(path, base)
    assert claims.changed is False and rewards.changed is False
    assert "pyproject.toml changed but" in claims.reason
    assert gate.decide(path, CLAIMS["ci"], base=base).matched == ("pyproject.toml",)


def test_other_paths_in_the_same_change_still_decide(repo: tuple[Path, str]) -> None:
    path, base = repo
    _commit(path, {"uv.lock": make_lock(rewards_extra=[_dep("scipy")]), "core/gateway/x.py": "x"})
    claims, rewards = _verdicts(path, base)
    assert claims.changed is True and claims.matched == (
        "core/gateway/x.py",
    )  # core: both products
    assert rewards.changed is True and "core/gateway/x.py" in rewards.matched


# ---- it fails open ---------------------------------------------------------------------------------


@pytest.mark.parametrize("broken", ["not = [valid toml", "version = 1\n", ""])
def test_an_unreadable_lockfile_counts_as_changed(repo: tuple[Path, str], broken: str) -> None:
    path, base = repo
    _commit(path, {"uv.lock": broken})
    claims, _ = _verdicts(path, base)
    assert claims.changed is True and "could not read uv.lock" in claims.reason


def test_a_missing_lockfile_at_the_base_counts_as_changed(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "-b", "main")
    base = _commit(tmp_path, {"README.md": "x"})
    _commit(tmp_path, {"uv.lock": make_lock()})
    claims = gate.decide(tmp_path, CLAIMS["deploy"], base=base)
    assert claims.changed is True and "missing" in claims.reason


# ---- the lockfile reader ------------------------------------------------------------------------------


def test_versions_extras_and_workspace_members_are_read_correctly() -> None:
    lock = (
        "version = 1\n"
        + _entry("root", "0", [_dep("lib", extra="fast"), _dep("pin", version="2.0")],
                 'source = { virtual = "." }')
        + _entry("lib", "1", [], extra='[package.optional-dependencies]\nfast = [{ name = "speedy" }]\n')
        + _entry("speedy", "3", [])
        + _entry("pin", "1.0", []) + _entry("pin", "2.0", [])
        + _entry("member", "0", [_dep("never-listed")], 'source = { editable = "m" }')
    )  # fmt: skip
    got = gate._names(gate.resolved_requirements(lock, "root"))
    assert got == {"lib==1", "speedy==3", "pin==2.0"}  # extra followed, the pinned version only
    with pytest.raises(gate.LockError):
        gate.resolved_requirements(lock, "absent")


def test_a_requirements_entry_never_matches_as_a_path_and_malformed_ones_are_refused() -> None:
    entry = "requirements:ai-portfolio+serve=uv.lock,pyproject.toml"
    assert gate.matches("uv.lock", entry) is False and gate.relevant(["uv.lock"], [entry]) == ()
    parsed = gate.parse_requirements_gate(entry)
    assert (parsed.package, parsed.groups, parsed.files) == (
        "ai-portfolio",
        ("serve",),
        ("uv.lock", "pyproject.toml"),
    )
    for bad in ("requirements:=uv.lock", "requirements:pkg=", "requirements:"):
        with pytest.raises(ValueError, match="malformed"):
            gate.parse_requirements_gate(bad)


# ---- the shipped lockfile and lists ---------------------------------------------------------------------


def test_the_real_lockfile_gives_each_product_its_own_closure() -> None:
    text = (ROOT / "uv.lock").read_text("utf-8")
    claims_gate = gate.parse_requirements_gate(
        next(p for p in CLAIMS["deploy"] if p.startswith("requirements:"))
    )
    rewards_gate = gate.parse_requirements_gate(
        next(p for p in REWARDS["deploy"] if p.startswith("requirements:"))
    )
    claims = {
        n.split("==")[0]
        for n in gate._names(
            gate.resolved_requirements(text, claims_gate.package, claims_gate.groups)
        )
    }
    rewards = {
        n.split("==")[0]
        for n in gate._names(
            gate.resolved_requirements(text, rewards_gate.package, rewards_gate.groups)
        )
    }
    assert {"fastapi", "spacy", "presidio-analyzer", "uvicorn", "alembic"} <= claims
    assert "scipy" not in claims and "spacy" not in rewards  # each image holds only its own
    assert {"fastapi", "scipy", "numpy", "uvicorn"} <= rewards
    assert "ruff" not in claims and "ruff" not in rewards  # the dev group is not in either image
