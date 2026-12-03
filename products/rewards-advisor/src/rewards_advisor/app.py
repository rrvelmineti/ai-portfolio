"""The Rewards Advisor API.

    set -a; source .env; set +a
    uv run uvicorn --factory rewards_advisor.app:create_app --port 8002 --log-level warning

Phase 0 serves the platform's ops routes (``/healthz``, ``/readyz``, ``/metrics``) and a
root document; the rules engine arrives in Phase 1. The app never migrates: the deploy
workflow does, with the owner role (ADR 0008; scripts/migrate_and_bootstrap.py).
"""

from __future__ import annotations

from ai_platform_common.db import get_engine, make_session_factory, normalize_url
from ai_platform_observability import install_observability
from fastapi import FastAPI
from sqlalchemy.orm import Session, sessionmaker

from rewards_advisor import PRODUCT
from rewards_advisor.settings import RewardsSettings
from rewards_advisor.wallet.api import build_wallet_router


def create_app(
    session_factory: sessionmaker[Session] | None = None,
    settings: RewardsSettings | None = None,
) -> FastAPI:
    """Build the app. Without a database URL it still serves (``/readyz`` says so)."""
    settings = settings or RewardsSettings.from_env()
    if session_factory is None and settings.database_url is not None:
        url = normalize_url(settings.database_url)
        session_factory = make_session_factory(get_engine(url))
    app = FastAPI(
        title="Rewards Advisor",
        version="0.1.0",
        docs_url=None if settings.hosted_demo else "/docs",
        redoc_url=None if settings.hosted_demo else "/redoc",
    )
    install_observability(app, session_factory, product=PRODUCT)

    app.include_router(build_wallet_router())

    @app.get("/", tags=["ops"])
    def root() -> dict[str, str]:
        """Which product this is (a visitor who opens the bare URL sees something)."""
        return {"product": PRODUCT, "status": "phase 1b: rules engine and wallet optimiser"}

    return app
