"""A small receiver for signed webhooks: the reference for how to verify one, and the test
double for the delivery tests.

    WEBHOOK_SECRET=whsec_... uv run uvicorn --factory claims_onboarding.notify.receiver:create_app

``POST /hook`` answers 204 for a payload signed with the secret within the replay window and
401 for anything else (missing or malformed header, wrong secret, altered body, old
timestamp). Accepted payloads are listed at ``GET /received``.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from ai_platform_common.config import get_env
from fastapi import FastAPI, HTTPException, Request, Response

from claims_onboarding.notify import sign


def create_app(secret: str | None = None, *, clock: Callable[[], float] = time.time) -> FastAPI:
    key = secret or get_env("WEBHOOK_SECRET")
    if not key:
        raise RuntimeError("WEBHOOK_SECRET is not set")
    app = FastAPI(title="Webhook receiver", docs_url=None, redoc_url=None, openapi_url=None)
    received: list[dict[str, Any]] = []
    app.state.received = received

    @app.post("/hook", status_code=204)
    async def hook(request: Request) -> Response:
        body = await request.body()
        if not sign.verify(key, request.headers.get(sign.HEADER), body, now=clock()):
            raise HTTPException(401, "bad signature")
        try:
            payload = json.loads(body)
        except ValueError:
            raise HTTPException(400, "not JSON") from None
        received.append({"event": request.headers.get("X-Claims-Event"), "payload": payload})
        del received[:-100]
        return Response(status_code=204)

    @app.get("/received")
    def listing() -> list[dict[str, Any]]:
        return received

    return app
