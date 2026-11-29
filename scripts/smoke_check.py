"""Smoke-check a deployed demo (run by the deploy workflow after each deploy; ADR 0008).

    DEMO_BASE_URL=https://... DEMO_VIEWER_PASSWORD=... uv run python scripts/smoke_check.py

Checks, in order:
1. ``GET /readyz`` returns 200 (retried while the host wakes up or rolls out);
2. the guest ``demo/demo-viewer`` can log in;
3. ``SMOKE_APP=platform`` (default): one ``POST /demo/ask`` succeeds with guardrails on (a
   "demo limit reached" 429 also counts as healthy: the app answered, the caps did their
   job). ``SMOKE_APP=claims`` (the Render deploy): ``GET /summary`` answers and reports the
   ``light`` profile, so a deploy that lost its light settings is rolled back.

Exit 0 when healthy, 1 when a check fails (the workflow then rolls back), 2 on missing
configuration. Prints no tokens or passwords.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable

import httpx
from ai_platform_common.config import get_env

QUESTION = "In one sentence, what does a claims onboarding assistant do?"


def smoke(
    client: httpx.Client,
    password: str,
    *,
    ready_timeout_s: float = 600,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    app: str = "platform",
    expected_commit: str | None = None,
) -> list[str]:
    """Run the checks; returns problems (empty when healthy)."""
    deadline = clock() + ready_timeout_s
    while True:
        try:
            status = client.get("/readyz").status_code
        except httpx.HTTPError as exc:
            status, error = 0, type(exc).__name__
        else:
            error = f"HTTP {status}"
        if status == 200:
            break
        if clock() >= deadline:
            return [f"/readyz never returned 200 (last: {error})"]
        sleep(10)

    def sign_in() -> str | None:
        form = {"username": "demo/demo-viewer", "password": password}
        login = client.post("/auth/login", data=form)
        return str(login.json()["access_token"]) if login.status_code == 200 else None

    login = client.post("/auth/login", data={"username": "demo/demo-viewer", "password": password})
    if login.status_code != 200:
        return [f"guest login failed: HTTP {login.status_code}"]
    token = login.json()["access_token"]
    if app == "claims":
        return _claims(client, token, sign_in, expected_commit, deadline, sleep, clock)
    r = client.post("/demo/ask", json={"question": QUESTION},
                    headers={"Authorization": f"Bearer {token}"})  # fmt: skip
    if r.status_code == 429 and str(r.json().get("detail", "")).startswith("Demo limit reached"):
        return []
    if r.status_code != 200:
        return [f"/demo/ask failed: HTTP {r.status_code}: {r.json().get('detail')}"]
    return []


def _same_commit(a: str, b: str) -> bool:
    """Full or short SHAs: equal when one is a prefix of the other (7+ characters)."""
    a, b = a.strip().lower(), b.strip().lower()
    return min(len(a), len(b)) >= 7 and (a.startswith(b) or b.startswith(a))


def _claims(client: httpx.Client, token: str, sign_in: Callable[[], str | None],
            expected: str | None, deadline: float, sleep: Callable[[float], None],
            clock: Callable[[], float]) -> list[str]:  # fmt: skip
    """``/summary`` answers with the light profile, from the expected commit if given (the
    old deploy keeps answering while the new one builds, so wait for the switch; a token
    that expires meanwhile is renewed)."""
    while True:
        r = client.get("/summary", headers={"Authorization": f"Bearer {token}"})
        if r.status_code == 401 and (fresh := sign_in()) is not None:
            token = fresh
            r = client.get("/summary", headers={"Authorization": f"Bearer {token}"})
        if r.status_code != 200:
            return [f"/summary failed: HTTP {r.status_code}"]
        body = r.json()
        if body.get("profile") != "light":
            return [f"/summary reports profile {body.get('profile')!r}, expected 'light'"]
        live = body.get("commit")
        if not expected or (live and _same_commit(live, expected)):
            return []
        if clock() >= deadline:
            return [f"the new commit never went live (live: {live!r}, expected {expected[:12]})"]
        sleep(30)


def main(argv: list[str] | None = None) -> int:
    base_url, password = get_env("DEMO_BASE_URL"), get_env("DEMO_VIEWER_PASSWORD")
    if not base_url or not password:
        print("missing env vars: DEMO_BASE_URL and DEMO_VIEWER_PASSWORD", file=sys.stderr)
        return 2
    with httpx.Client(base_url=base_url, timeout=60, follow_redirects=True) as client:
        problems = smoke(client, password, app=get_env("SMOKE_APP") or "platform",
                         expected_commit=get_env("EXPECTED_COMMIT"),
                         ready_timeout_s=float(get_env("SMOKE_TIMEOUT_S") or 600))  # fmt: skip
    for problem in problems:
        print(f"FAIL {problem}", file=sys.stderr)
    if not problems:
        print("smoke check passed: /readyz, guest login, and the app's own check")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
