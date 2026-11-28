"""Minimal screens: ``/ui/intake`` (sign in, pick a client, upload a file, read the intake
report, adjust the parse settings) and ``/ui/mapping`` (suggestions per column with
confidence and reason; approve, edit or reject, in bulk). Self-contained (no external scripts),
strict CSP; every action goes through the same API (and its roles and audit)."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)

PAGE = Path(__file__).with_name("intake.html").read_text(encoding="utf-8")
MAPPING_PAGE = Path(__file__).with_name("mapping.html").read_text(encoding="utf-8")
RULES_PAGE = Path(__file__).with_name("rules.html").read_text(encoding="utf-8")


def build_ui_router() -> APIRouter:
    router = APIRouter(include_in_schema=False)

    @router.get("/ui/intake")
    def intake_page() -> HTMLResponse:
        return HTMLResponse(PAGE, headers={"Content-Security-Policy": CSP})

    @router.get("/ui/mapping")
    def mapping_page() -> HTMLResponse:
        """Suggestions per column with confidence and reason; approve, edit or reject."""
        return HTMLResponse(MAPPING_PAGE, headers={"Content-Security-Policy": CSP})

    @router.get("/ui/rules")
    def rules_page() -> HTMLResponse:
        """Run rules, results by rule and column, the builder, approvals, AI suggestions."""
        return HTMLResponse(RULES_PAGE, headers={"Content-Security-Policy": CSP})

    return router
