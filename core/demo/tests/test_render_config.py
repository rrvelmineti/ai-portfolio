"""render.yaml stays startable on Render (ADR 0008).

A quoted ``sh -c '...'`` dockerCommand reached the container with its quotes still on and
it exited 127. So there's no dockerCommand: the image's exec-form CMD runs
``scripts/start_runtime.sh``, and ``START_APP`` picks the claims app.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


def _service() -> dict[str, object]:
    blueprint = yaml.safe_load((ROOT / "render.yaml").read_text("utf-8"))
    (service,) = blueprint["services"]
    return dict(service)


def _env() -> dict[str, dict[str, object]]:
    return {e["key"]: e for e in _service()["envVars"]}  # type: ignore[attr-defined]


def test_start_needs_no_host_command_parsing() -> None:
    assert "dockerCommand" not in _service()
    assert _env()["START_APP"]["value"] == "claims"
    cmd = re.search(r"^CMD (\[.*\])$", (ROOT / "Dockerfile").read_text("utf-8"), re.M)
    assert cmd is not None and json.loads(cmd.group(1)) == ["bash", "scripts/start_runtime.sh"]
    script = (ROOT / "scripts" / "start_runtime.sh").read_text("utf-8")
    claims = script[script.index("claims)") :]
    assert "claims_onboarding.app:create_app" in claims and '--port "${PORT:-8081}"' in claims


def test_free_plan_light_profile_and_health_check() -> None:
    service, env = _service(), _env()
    assert (service["plan"], service["runtime"], service["region"]) == (
        "free",
        "docker",
        "virginia",
    )
    assert service["healthCheckPath"] == "/healthz" and service["branch"] == "deploy"
    assert env["RUNTIME_PROFILE"]["value"] == "light" and env["DEPLOY_PROFILE"]["value"] == "light"
    assert "DEMO_ADMIN_PASSWORD" not in env  # the admin password never goes to the host
    for secret in ("DATABASE_URL", "CLAIMS_FILE_KEYS", "CLAIMS_HASH_KEYS", "GEMINI_API_KEY"):
        assert env[secret].get("sync") is False and "value" not in env[secret]
