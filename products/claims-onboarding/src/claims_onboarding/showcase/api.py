"""``GET /stats`` (viewer and up): live counts plus the committed evaluation results."""

# no `from __future__ import annotations`: FastAPI resolves the local Annotated aliases below

from dataclasses import asdict
from typing import Annotated, Any

from ai_platform_auth import Auth, Role, TenantScope, User
from ai_platform_common.config import get_bool
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy.orm import Session

from claims_onboarding.showcase import results as registry
from claims_onboarding.showcase.metrics import live_metrics
from claims_onboarding.showcase.samples import SAMPLES, read_sample


def build_showcase_router(auth: Auth) -> APIRouter:
    router = APIRouter(tags=["showcase"])
    SessionDep = Annotated[Session, Depends(auth.get_session, scope="function")]  # noqa: N806
    ScopeDep = Annotated[TenantScope, Depends(auth.get_tenant_scope)]  # noqa: N806
    Viewer = Annotated[User, Depends(auth.require_role(Role.VIEWER))]  # noqa: N806

    @router.get("/stats")
    def stats(_user: Viewer, scope: ScopeDep, session: SessionDep) -> dict[str, Any]:
        """Live numbers for this tenant (counts only) and the committed results, each with
        the repo path of the doc it comes from."""
        try:
            evaluation = [asdict(r) for r in registry.build()]
        except (OSError, KeyError, ValueError):  # results not shipped in this build
            evaluation = []
        return {"live": live_metrics(session, scope), "evaluation": evaluation}

    @router.get("/usage/ai")
    def ai_usage(user: Viewer, session: SessionDep) -> dict[str, Any]:
        """What AI the signed-in user may still use today, before they press a button (counts
        and times only; reading it counts nothing). ``enabled`` is false when the host has no
        caps (a local demo)."""
        if not get_bool("DEMO_AI_CAPS", False):
            return {"enabled": False}
        from ai_platform_demo.usage import UsageCaps, is_rehearsal_user, quota_status

        caps = UsageCaps.from_env()
        return quota_status(
            session, user.id, caps, rehearsal=is_rehearsal_user(session, user.id, caps)
        )

    @router.get("/assistant/example")
    def recorded_example(_user: Viewer) -> dict[str, Any]:
        """The recorded example answer shown when a visitor's AI allowance is used up: a real,
        verified answer about the evaluation's example organisation, labelled as recorded."""
        import json

        from claims_onboarding.assistant.recorded import EXAMPLE_PATH

        try:
            data: dict[str, Any] = json.loads(EXAMPLE_PATH.read_text("utf-8"))
        except OSError:
            raise HTTPException(404, "no recorded example is shipped with this build") from None
        return data

    @router.get("/samples")
    def samples(_user: Viewer) -> list[dict[str, str]]:
        """The synthetic sample files a visitor can download and upload."""
        return [asdict(s) for s in SAMPLES]

    @router.get("/samples/{name}")
    def sample(name: str, _user: Viewer) -> Response:
        found = read_sample(name)
        if found is None:
            raise HTTPException(404, "no such sample")
        _s, data, filename = found
        return Response(
            data,
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    return router
