"""Smoke check of a deployed Rewards Advisor (standard library only).

    REWARDS_DEMO_BASE_URL=https://... EXPECTED_COMMIT=<sha> python smoke_check.py

Waits (a free Render build takes minutes) until ``/healthz`` answers, then requires
``/readyz`` to report the database ``ok``. Exit 0 when healthy, 1 otherwise.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request


def fetch(url: str, timeout: float = 20.0) -> tuple[int, dict[str, object]]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - https base URL from CI
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, {}


def main() -> int:
    base = os.environ.get("REWARDS_DEMO_BASE_URL", "").rstrip("/")
    if not base.startswith("https://"):
        print("REWARDS_DEMO_BASE_URL must be an https URL", file=sys.stderr)
        return 2
    deadline = time.monotonic() + float(os.environ.get("SMOKE_TIMEOUT_S", "1200"))
    while True:
        try:
            status, _ = fetch(base + "/healthz")
            if status == 200:
                break
        except OSError:
            pass
        if time.monotonic() > deadline:
            print("smoke: /healthz never answered", file=sys.stderr)
            return 1
        time.sleep(10)
    status, body = fetch(base + "/readyz")
    if status != 200 or body.get("database") != "ok":
        print(f"smoke: /readyz returned {status} {body}", file=sys.stderr)
        return 1
    print("smoke: healthz and readyz ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
