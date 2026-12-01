"""Check the security headers a browser actually receives from the live demo (ADR 0026).

    uv run python scripts/check_headers.py https://claims-onboarding-demo.onrender.com

Render's edge adds none of these for a Docker web service, so what arrives is what the app
sends. This fetches every screen, the static files, public JSON, and error responses through the
edge, and fails (exit 1) if any lacks the full set, if a CSP allows inline code, or if the
interactive docs are reachable on the hosted demo.
"""

from __future__ import annotations

import sys
import urllib.error
import urllib.request
from typing import NamedTuple

from claims_onboarding.security import API_CSP, HSTS, PERMISSIONS_POLICY, UI_CSP
from claims_onboarding.ui import PAGES, STATIC

COMMON = {
    "strict-transport-security": HSTS,
    "x-content-type-options": "nosniff",
    "referrer-policy": "strict-origin-when-cross-origin",
    "permissions-policy": PERMISSIONS_POLICY,
}


class Answer(NamedTuple):
    status: int
    headers: dict[str, str]


def fetch(url: str, method: str = "GET") -> Answer:
    request = urllib.request.Request(url, method=method)  # noqa: S310 - the demo's https URL
    try:
        with urllib.request.urlopen(request, timeout=60) as r:  # noqa: S310
            return Answer(r.status, {k.lower(): v for k, v in r.headers.items()})
    except urllib.error.HTTPError as exc:  # a 401/404/422 still carries the headers
        return Answer(exc.code, {k.lower(): v for k, v in exc.headers.items()})


def problems_for(path: str, answer: Answer, csp: str | None) -> list[str]:
    out = [f"{path} ({answer.status}): {name} is {answer.headers.get(name)!r}, expected {value!r}"
           for name, value in COMMON.items() if answer.headers.get(name) != value]  # fmt: skip
    got = answer.headers.get("content-security-policy", "")
    if csp is not None and got != csp:
        out.append(f"{path} ({answer.status}): CSP is {got!r}, expected {csp!r}")
    if "unsafe-inline" in got or "unsafe-eval" in got:
        out.append(f"{path}: the CSP allows inline or eval code: {got!r}")
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)  # noqa: T201
        return 2
    base = argv[0].rstrip("/")
    problems: list[str] = []
    checks: list[tuple[str, int | None, str | None]] = [
        *((path, 200, UI_CSP) for path in sorted(PAGES)),
        *((f"/ui/static/{name}", 200, API_CSP) for name in sorted(STATIC)),
        ("/healthz", 200, API_CSP),
        ("/ui/summary", 200, API_CSP),
        ("/openapi.json", 200, API_CSP),
        ("/auth/me", 401, API_CSP),  # an error response
        ("/no/such/route", 404, API_CSP),
        ("/docs", 404, None),
        ("/redoc", 404, None),  # interactive docs are off on the demo
    ]
    for path, expected, csp in checks:
        answer = fetch(base + path)
        if answer.status != expected:
            problems.append(f"{path}: status {answer.status}, expected {expected}")
        problems += problems_for(path, answer, csp)
    print(f"checked {len(checks)} URLs at {base}")  # noqa: T201
    for line in problems:
        print("FAIL", line)  # noqa: T201
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
