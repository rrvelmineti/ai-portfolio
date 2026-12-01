"""Security headers on every response (ADR 0026).

Render's edge adds none of these for a Docker web service (its ``headers`` setting is for static
sites), so the app sends them all, and a post-deploy check asserts what the browser receives
through the edge (``scripts/check_headers.py``).

- **Screens** (``/ui`` HTML): a strict CSP, with no ``'unsafe-inline'`` anywhere: every script is
  an external file under ``/ui/static`` and every style comes from the stylesheet.
- **API responses** (JSON, errors, downloads): ``default-src 'none'``. A download that is a
  document in its own right (the issue letter's HTML) sets its own CSP, which this leaves alone.
- ``/docs`` and ``/redoc`` (only off the hosted demo) carry no CSP: they need CDN scripts.
- All responses: HSTS, ``nosniff``, a referrer policy and a restrictive permissions policy.
"""

from __future__ import annotations

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

UI_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self' data:; form-action 'self'; frame-ancestors 'none'; object-src 'none'; "
    "base-uri 'self'"
)
API_CSP = "default-src 'none'; frame-ancestors 'none'"
HSTS = "max-age=31536000"  # one year; no preload (we do not own the parent domain)
PERMISSIONS_POLICY = (
    "accelerometer=(), camera=(), geolocation=(), gyroscope=(), magnetometer=(), "
    "microphone=(), payment=(), usb=(), interest-cohort=()"
)
STATIC_HEADERS = {
    "Strict-Transport-Security": HSTS,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": PERMISSIONS_POLICY,
}


DOCS_PATHS = ("/docs", "/redoc")  # FastAPI's interactive docs (local only): CDN scripts, no CSP


def is_screen(path: str) -> bool:
    """A page of the UI (HTML), as opposed to an API route or a static asset."""
    return path == "/ui" or (path.startswith("/ui/") and not path.startswith("/ui/static/")
                             and path not in ("/ui/guests", "/ui/summary"))  # fmt: skip


class SecurityHeadersMiddleware:
    """Pure ASGI, so it also covers responses made by exception handlers and other middleware."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        screen = is_screen(scope["path"])

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in STATIC_HEADERS.items():
                    headers.setdefault(name, value)
                if not scope["path"].startswith(DOCS_PATHS):
                    headers.setdefault("Content-Security-Policy", UI_CSP if screen else API_CSP)
            await send(message)

        await self.app(scope, receive, send_with_headers)
