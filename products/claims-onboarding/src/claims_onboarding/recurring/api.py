"""Recurring files over HTTP (Phase 8; ADR 0020).

Reading is for any signed-in role (viewer and up); accepting an exception is for a manager.
No ``from __future__ import annotations``: FastAPI needs the real ``Depends`` objects.
"""

import uuid
from typing import Annotated, Any

from ai_platform_auth import Auth, NotFound, Role, TenantScope, User
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from claims_onboarding import service
from claims_onboarding.models import ClaimsFile, Client
from claims_onboarding.recurring import service as recurring


class AcceptIn(BaseModel):
    note: str = Field(default="", max_length=1000)
    parse_settings_confirmed: bool = False  # required when a column's format changed


def build_recurring_router(auth: Auth) -> APIRouter:
    router = APIRouter(tags=["recurring"])
    SessionDep = Annotated[Session, Depends(auth.get_session, scope="function")]  # noqa: N806
    ScopeDep = Annotated[TenantScope, Depends(auth.get_tenant_scope)]  # noqa: N806
    Viewer = Annotated[User, Depends(auth.require_role(Role.VIEWER))]  # noqa: N806
    Manager = Annotated[User, Depends(auth.require_role(Role.MANAGER))]  # noqa: N806

    @router.get("/recurring/exceptions")
    def list_exceptions(_user: Viewer, scope: ScopeDep, session: SessionDep) -> dict[str, Any]:
        """Recurring files waiting for a person, each with the reasons and what to do next."""
        items = recurring.exceptions(session, scope)
        return {"count": len(items), "exceptions": items}

    @router.get("/recurring/auto-accepted")
    def recently_auto_accepted(
        _user: Viewer, scope: ScopeDep, session: SessionDep,
        days: Annotated[int, Query(ge=1, le=90)] = 7,
    ) -> dict[str, Any]:  # fmt: skip
        """Files the system accepted on its own: so what passed unseen can be looked at."""
        items = recurring.recent_auto_accepted(session, scope, days=days)
        return {"count": len(items), "days": days, "files": items}

    @router.get("/files/{file_id}/recurring")
    def file_check(file_id: uuid.UUID, _user: Viewer, scope: ScopeDep,
                   session: SessionDep) -> dict[str, Any]:  # fmt: skip
        """One recurring file's check: reasons, the schema diff and the drift numbers."""
        file = service.get_file(session, scope, file_id)
        check = recurring.get_check(session, scope, file.id)
        if check is None:
            raise NotFound("this isn't a recurring file")
        client = session.get(Client, file.client_id)
        assert client is not None  # noqa: S101 - the file's own client
        item = recurring._item(check, file, client)  # noqa: SLF001
        item.update(schema_diff=check.schema_diff, drift=check.drift, note=check.note)
        return item

    @router.post("/files/{file_id}/accept")
    def accept(file_id: uuid.UUID, body: AcceptIn, user: Manager, scope: ScopeDep,
               session: SessionDep) -> dict[str, Any]:  # fmt: skip
        """A manager accepts a recurring file's exceptions (four-eyes: not someone who approved
        one of its mappings). A note is required when there is a real reason; confirm the
        client's parse settings when a column's format changed."""
        check = recurring.accept_exception(
            session,
            scope,
            user,
            file_id,
            note=body.note,
            parse_settings_confirmed=body.parse_settings_confirmed,
        )
        session.commit()
        file = session.scalars(select(ClaimsFile).where(ClaimsFile.id == file_id)).one()
        client = session.get(Client, file.client_id)
        assert client is not None  # noqa: S101
        return recurring._item(check, file, client)  # noqa: SLF001

    return router


__all__ = ["AcceptIn", "build_recurring_router"]
