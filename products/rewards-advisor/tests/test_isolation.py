"""Rewards is its own deploy unit (ADR 0029): nothing it deploys or runs is shared with Claims.

These read the real files (Dockerfiles, Blueprints, workflows, path lists) and fail when one
starts to share a name, a branch, a lock, a secret or a path list with the Claims demo.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[3]
PRODUCT = ROOT / "products" / "rewards-advisor"


def _gate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("path_gate", ROOT / "scripts/path_gate.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["path_gate"] = module
    spec.loader.exec_module(module)
    return module


gate = _gate()


def _service(path: Path) -> dict[str, Any]:
    (service,) = yaml.safe_load(path.read_text("utf-8"))["services"]
    return dict(service)


def _lists(path: Path) -> dict[str, list[str]]:
    return dict(gate.parse_lists(path.read_text("utf-8")))


def _hit(path: str, patterns: list[str]) -> bool:
    return any(gate.matches(path, p) for p in patterns)


# ---- the Blueprint ---------------------------------------------------------------------


def test_own_render_service_branch_and_dockerfile() -> None:
    mine, claims = _service(PRODUCT / "render.yaml"), _service(ROOT / "render.yaml")
    assert mine["name"] == "rewards-advisor-demo" and mine["name"] != claims["name"]
    assert mine["branch"] == "deploy-rewards" and claims["branch"] == "deploy"
    assert mine["dockerfilePath"] == "./products/rewards-advisor/Dockerfile"
    assert mine["plan"] == "free" and mine["region"] == claims["region"] == "virginia"
    assert mine["healthCheckPath"] == "/healthz" and "dockerCommand" not in mine


def test_every_setting_is_rewards_prefixed_and_no_secret_is_a_literal() -> None:
    env = _service(PRODUCT / "render.yaml")["envVars"]
    for entry in env:
        assert entry["key"].startswith("REWARDS_"), entry["key"]
        if "SECRET" in entry["key"] or "URL" in entry["key"] or "KEY" in entry["key"]:
            assert entry.get("sync") is False and "value" not in entry, entry["key"]
    assert "DATABASE_URL" not in {e["key"] for e in env}  # the bare name is Claims'


def test_the_root_blueprint_is_still_only_the_claims_service() -> None:
    claims = _service(ROOT / "render.yaml")
    assert claims["name"] == "claims-onboarding-demo" and claims["branch"] == "deploy"
    assert claims["dockerfilePath"] == "./Dockerfile"
    assert "rewards" not in (ROOT / "render.yaml").read_text("utf-8").lower()


# ---- the image -------------------------------------------------------------------------


def test_the_image_copies_core_and_this_product_only() -> None:
    text = (PRODUCT / "Dockerfile").read_text("utf-8")
    copies = re.findall(r"^COPY (?:--\S+ )*(.+)$", text, re.M)
    sources = {c.split()[0] for c in copies}
    assert {"core", "products/rewards-advisor"} <= sources
    claims = [s for s in sources if "claims" in s]
    assert claims == ["products/claims-onboarding/pyproject.toml"]  # the manifest uv reads
    assert "--package rewards-advisor" in text
    assert "scripts" not in sources and not any(s.startswith("docs") for s in sources)


def test_the_base_images_are_the_same_pinned_digests_as_the_root_dockerfile() -> None:
    pin = re.compile(r"^FROM (\S+@sha256:[0-9a-f]{64})", re.M)
    assert pin.findall((PRODUCT / "Dockerfile").read_text("utf-8")) == pin.findall(
        (ROOT / "Dockerfile").read_text("utf-8")
    )


def test_the_image_runs_non_root_with_a_start_command_without_shell_quoting() -> None:
    text = (PRODUCT / "Dockerfile").read_text("utf-8")
    assert "USER 10001:10001" in text and re.search(r'^CMD \["bash", "start.sh"\]$', text, re.M)
    assert "--factory rewards_advisor.app:create_app" in (PRODUCT / "start.sh").read_text("utf-8")


# ---- the deploy workflow ---------------------------------------------------------------


def _workflow(name: str) -> dict[str, Any]:
    return dict(yaml.safe_load((ROOT / ".github/workflows" / name).read_text("utf-8")))


def test_own_concurrency_group_and_inert_until_enabled() -> None:
    mine, claims = _workflow("rewards-deploy.yml"), _workflow("deploy.yml")
    assert mine["concurrency"]["group"] == "demo-database-rewards"
    assert claims["concurrency"]["group"] == "demo-database"
    text = (ROOT / ".github/workflows/rewards-deploy.yml").read_text("utf-8")
    assert "vars.REWARDS_DEPLOY_ENABLED == 'true'" in text
    assert "deploy-rewards" in text and "refs/heads/deploy\n" not in text


def test_the_workflow_reads_only_rewards_secrets_and_variables() -> None:
    text = (ROOT / ".github/workflows/rewards-deploy.yml").read_text("utf-8")
    refs = re.findall(r"\b(?:secrets|vars)\.([A-Z0-9_]+)", text)
    assert refs and all(r.startswith("REWARDS_") for r in refs), refs
    for claims_name in ("NEON_OWNER_DATABASE_URL", "APP_DB_PASSWORD", "DEMO_", "CLAIMS_"):
        assert not re.search(rf"(secrets|vars)\.{claims_name}", text)


def test_the_claims_workflows_do_not_use_the_rewards_names() -> None:
    ci = (ROOT / ".github/workflows/ci.yml").read_text("utf-8")
    assert not re.search(r"(secrets|vars)\.REWARDS_", ci)  # CI needs no Rewards credential
    assert "demo-database-rewards" not in ci
    for wf in (ROOT / ".github/workflows").glob("*.yml"):
        if wf.name.startswith("rewards-") or wf.name == "ci.yml":
            continue  # ci.yml runs the Rewards job (it reads only the changes output)
        text = wf.read_text("utf-8")
        assert "demo-database-rewards" not in text and "deploy-rewards" not in text, wf.name
        assert not re.search(r"(secrets|vars)\.REWARDS_", text), wf.name


# ---- the path lists --------------------------------------------------------------------


def test_a_rewards_only_change_never_matches_a_claims_list() -> None:
    claims = _lists(ROOT / ".github/claims-paths.txt")
    rewards = _lists(PRODUCT / "paths.txt")
    changed = [
        "products/rewards-advisor/src/rewards_advisor/app.py",
        "products/rewards-advisor/Dockerfile",
        "products/rewards-advisor/paths.txt",
        "products/rewards-advisor/render.yaml",
        ".github/workflows/rewards-deploy.yml",
    ]
    for path in changed:
        assert not _hit(path, claims["deploy"]), path
    for path in changed[:4]:
        assert _hit(path, rewards["deploy"]), path


def test_core_is_on_every_products_lists() -> None:
    claims, rewards = _lists(ROOT / ".github/claims-paths.txt"), _lists(PRODUCT / "paths.txt")
    for lists in (claims, rewards):
        assert _hit("core/gateway/src/ai_platform_gateway/gateway.py", lists["deploy"])
        assert _hit("core/gateway/src/ai_platform_gateway/gateway.py", lists["ci"])


def test_a_claims_only_change_does_not_redeploy_rewards() -> None:
    rewards = _lists(PRODUCT / "paths.txt")
    for path in (
        "products/claims-onboarding/src/claims_onboarding/app.py",
        "render.yaml",
        "Dockerfile",
        "scripts/seed_demo.py",
        ".github/workflows/deploy.yml",
        "docs/plan.md",
    ):
        assert not _hit(path, rewards["deploy"]), path


def test_the_root_lock_and_pyproject_count_only_when_the_products_own_requirements_change() -> None:
    claims, rewards = _lists(ROOT / ".github/claims-paths.txt"), _lists(PRODUCT / "paths.txt")
    for lists, package in ((claims, "ai-portfolio"), (rewards, "rewards-advisor")):
        gates = [
            gate.parse_requirements_gate(p)
            for p in lists["deploy"]
            if p.startswith("requirements:")
        ]
        assert [(g.package, g.files) for g in gates] == [(package, ("uv.lock", "pyproject.toml"))]
        assert not _hit("uv.lock", lists["deploy"])  # no longer a plain path match for the deploy
        for path in ("uv.lock", "pyproject.toml"):
            assert _hit(path, lists["ci"])  # the tests read these files whole: they always count
    claims_gate = gate.parse_requirements_gate(
        next(p for p in claims["deploy"] if p.startswith("requirements:"))
    )
    assert set(claims_gate.groups) == {
        "nlp-models",
        "nlp-models-light",
        "serve",
    }  # what the image builds


# ---- the Claims image stays Claims-only ------------------------------------------------


def test_the_claims_image_does_not_install_rewards() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text("utf-8")
    deps = pyproject[pyproject.index("dependencies = [") : pyproject.index("[dependency-groups]")]
    assert "rewards" not in deps  # the root project's own dependencies are what Claims installs
    dev = pyproject[pyproject.index("dev = [") : pyproject.index("[tool.uv]")]
    assert "rewards-advisor" in dev  # tests only: both Claims image profiles skip the dev group
