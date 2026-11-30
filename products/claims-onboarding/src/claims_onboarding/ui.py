"""The claims screens, in walkthrough order: ``/ui`` (home and headline results), then
Clients, Intake, Privacy report, Mapping, Rules and Sign-off. Each page is static HTML that
shares one stylesheet and one script (``static/``): a header with the signed-in user, the
sign-in form (the token is kept in sessionStorage for the tab), status badges and a file
picker. No external scripts or fonts; a strict CSP. Every action goes through the same API,
with its roles and audit."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response

CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)
HERE = Path(__file__).parent
PAGES = {
    "/ui": "home.html",
    "/ui/clients": "clients.html",
    "/ui/intake": "intake.html",
    "/ui/privacy": "privacy.html",
    "/ui/mapping": "mapping.html",
    "/ui/rules": "rules.html",
    "/ui/signoff": "signoff.html",
    "/ui/profiles": "profiles.html",
    "/ui/exceptions": "exceptions.html",
    "/ui/metrics": "metrics.html",
}
STATIC = {"app.css": "text/css; charset=utf-8", "app.js": "text/javascript; charset=utf-8"}
_HTML = {path: (HERE / name).read_text(encoding="utf-8") for path, name in PAGES.items()}
_STATIC = {name: (HERE / "static" / name).read_bytes() for name in STATIC}


def _endpoint(path: str) -> Callable[[], HTMLResponse]:
    def page() -> HTMLResponse:
        return HTMLResponse(_HTML[path], headers={"Content-Security-Policy": CSP})

    return page


def build_ui_router() -> APIRouter:
    router = APIRouter(include_in_schema=False)

    @router.get("/")
    def root() -> RedirectResponse:
        """The bare URL (the hosted demo's link) opens the home screen."""
        return RedirectResponse("/ui", status_code=307)

    for path in PAGES:
        router.add_api_route(path, _endpoint(path), methods=["GET"])

    @router.get("/ui/guests")
    def guests() -> list[dict[str, str]]:
        """Guest logins for the sign-in card: only guests whose password is configured on
        this host (the hosted demo, ADR 0008), never the admin. Empty locally."""
        from ai_platform_demo.landing import TENANT, guest_logins

        return [{"username": f"{TENANT}/{g.username}", "role": g.role, "password": pw}
                for g, pw in guest_logins() if pw]  # fmt: skip

    @router.get("/ui/summary")
    def public_summary() -> dict[str, Any]:
        """The committed results only (no sign-in, no tenant data) for a signed-out visitor's
        home screen: the same numbers the signed-in ``/summary`` carries, minus the live count."""
        from claims_onboarding.summary import deploy_profile, results_numbers
        from claims_onboarding.synthetic.dictionary import DOCS_DIR

        profile = deploy_profile()
        return {"profile": profile, **results_numbers(DOCS_DIR, profile)}

    @router.get("/ui/static/{name}")
    def static(name: str) -> Response:
        if name not in _STATIC:
            raise HTTPException(404, "not found")
        return Response(_STATIC[name], media_type=STATIC[name],
                        headers={"Cache-Control": "no-cache",
                                 "X-Content-Type-Options": "nosniff"})  # fmt: skip

    return router
