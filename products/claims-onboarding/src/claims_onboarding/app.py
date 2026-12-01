"""The claims onboarding API (Spec 1).

    set -a; source .env; set +a
    uv run uvicorn --factory claims_onboarding.app:create_app --port 8001 --log-level warning

Mounts the shared platform through each component's ``install()``:

- auth: ``/auth/*`` login, roles, tenants, the audit middleware;
- observability: request IDs, JSON access log, ``/metrics``, ``/healthz``, ``/readyz``;
- guardrails: PII masking and injection defence on every AI call, ``/approvals``.

Migrations never run at startup unless ``RUN_MIGRATIONS_ON_START=true`` (local only);
deployments migrate from CI with the owner role (ADR 0008).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from ai_platform_auth import Auth
from ai_platform_auth.db import migrate as migrate_auth
from ai_platform_common.config import get_bool, get_env
from ai_platform_common.db import database_url, get_engine, make_session_factory
from ai_platform_gateway.hooks import CallRefused
from ai_platform_guardrails import check_sensitive_mode, install_guardrails
from ai_platform_guardrails.db import migrate as migrate_guardrails
from ai_platform_observability import install_observability
from ai_platform_observability.db import migrate as migrate_observability
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, sessionmaker

from claims_onboarding.api import build_router
from claims_onboarding.assistant.api import build_assistant_router
from claims_onboarding.db import migrate as migrate_claims
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.notify.delivery import Notifier
from claims_onboarding.recurring.api import build_recurring_router
from claims_onboarding.security import SecurityHeadersMiddleware
from claims_onboarding.showcase.api import build_showcase_router
from claims_onboarding.ui import build_ui_router

PRODUCT = "claims-onboarding"


def create_app(
    session_factory: sessionmaker[Session] | None = None,
    *,
    run_migrations: bool | None = None,
    ingestion: Ingestion | None = None,
    notifier: Notifier | None = None,
) -> FastAPI:
    """Build the app. Refuses to start (ConfigError) without a valid JWT_SECRET.

    Uploads need ``CLAIMS_FILE_KEYS`` and ``CLAIMS_HASH_KEYS`` (and ``CLAIMS_STORAGE``);
    without them the rest of the app works and uploads answer 503.
    """
    check_sensitive_mode()  # real data only with the evidence (ADR 0025); synthetic otherwise
    injected_factory = session_factory is not None
    if run_migrations is None:
        run_migrations = get_bool("RUN_MIGRATIONS_ON_START", False)
    if session_factory is None:
        url = database_url()
        if run_migrations:
            for migrate in (migrate_auth, migrate_observability, migrate_guardrails,
                            migrate_claims):  # fmt: skip
                migrate(url)
        session_factory = make_session_factory(get_engine(url))
    auth = Auth.from_env(session_factory)

    startup: list[Callable[[], None]] = []

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        for hook in startup:
            hook()
        yield

    # The hosted demo has no interactive docs (they load scripts from a CDN, which the strict CSP
    # refuses); the API reference is docs/openapi.json, kept in step with the app by a test.
    hosted_demo = get_env("APP_ENV") == "demo"
    app = FastAPI(title="Claims onboarding", version="0.1.0", lifespan=lifespan,
                  docs_url=None if hosted_demo else "/docs",
                  redoc_url=None if hosted_demo else "/redoc")  # fmt: skip
    auth.install(app)
    install_observability(app, session_factory, product=PRODUCT,
                          trusted_proxies=auth.settings.trusted_proxies)  # fmt: skip
    install_guardrails(app, auth, session_factory)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        """FastAPI's 422, except that a rejected ``credentials`` field is never echoed back."""
        errors = [
            {
                k: v
                for k, v in dict(err).items()
                if not (k in ("input", "ctx") and "credentials" in err["loc"])
            }  # noqa: E501
            for err in exc.errors()
        ]
        return JSONResponse({"detail": jsonable_encoder(errors)}, status_code=422)

    if get_bool("DEMO_AI_CAPS", False):  # the hosted demo (ADR 0008): every AI call capped
        from ai_platform_demo.metering import install_metering
        from ai_platform_demo.usage import UsageCaps

        install_metering(session_factory, UsageCaps.from_env())

    @app.exception_handler(CallRefused)
    def refused(_request: Request, exc: CallRefused) -> JSONResponse:
        """A usage cap refused an AI call: say so (429), with when it resets if known."""
        body: dict[str, str] = {"detail": exc.message}
        headers: dict[str, str] = {}
        resets_at = getattr(exc, "resets_at", None)
        if resets_at is not None:
            body["resets_at"] = resets_at.isoformat()
            retry = int((resets_at - datetime.now(UTC)).total_seconds())
            headers["Retry-After"] = str(max(1, retry))
        return JSONResponse(body, status_code=429, headers=headers)

    if ingestion is None and get_env("CLAIMS_FILE_KEYS") and get_env("CLAIMS_HASH_KEYS"):
        ingestion = Ingestion.from_env()
    if notifier is None:
        # an injected session factory (tests, embedding) delivers inline; a real deployment
        # delivers on a background thread so a slow receiver never delays a request
        notifier = Notifier(session_factory,
                            file_keys=ingestion.file_keys if ingestion else None,
                            spawn=(lambda fn: fn()) if injected_factory else None)  # fmt: skip
    notifier.install()
    startup.append(notifier.start)  # resend what was still pending when we last stopped
    app.include_router(build_router(auth, ingestion, notifier))
    app.include_router(build_assistant_router(auth))
    app.include_router(build_recurring_router(auth))
    app.include_router(build_showcase_router(auth))
    app.include_router(build_ui_router())
    app.add_middleware(
        SecurityHeadersMiddleware
    )  # added last: outermost, so it covers every response
    return app
