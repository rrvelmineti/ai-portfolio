"""The assistant's HTTP endpoints (read-only; any signed-in role, viewer and up).

No ``from __future__ import annotations``: FastAPI needs the real ``Depends`` objects in
the signatures (the same rule as ``claims_onboarding.api``).
"""

import uuid
from typing import Annotated

from ai_platform_auth import Auth, Role, TenantScope, User
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from claims_onboarding import service
from claims_onboarding.assistant import answer as engine
from claims_onboarding.assistant import facts as fx


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=engine.MAX_QUESTION)


class FactOut(BaseModel):
    id: str
    key: str
    text: str
    blocking: bool
    link: str | None = None
    next_step: str | None = None


class ItemOut(BaseModel):
    text: str
    facts: list[str]
    link: str | None = None
    next_step: str | None = None
    from_model: bool


class LinkOut(BaseModel):
    label: str
    href: str


class ClientRef(BaseModel):
    id: uuid.UUID
    code: str
    name: str


class AnswerOut(BaseModel):
    intent: str
    refusal: str | None = None
    client: ClientRef | None = None
    summary: str
    items: list[ItemOut]
    facts: list[FactOut]
    links: list[LinkOut]
    answered_by: str  # model | rules | refusal
    fallback_used: bool
    model: str | None = None
    dropped: int = 0
    backfilled: int = 0


class BlockersOut(BaseModel):
    client: ClientRef
    blockers: list[FactOut]
    facts: list[FactOut]


def _fact(f: fx.Fact) -> FactOut:
    return FactOut(id=f.id, key=f.key, text=f.text, blocking=f.blocking, link=f.link,
                   next_step=f.next_step)  # fmt: skip


def render(a: engine.Answer) -> AnswerOut:
    return AnswerOut(
        intent=str(a.intent), refusal=a.refusal,
        client=ClientRef(id=a.client.id, code=a.client.code, name=a.client.name)
        if a.client else None,
        summary=a.summary,
        items=[ItemOut(text=i.text, facts=i.facts, link=i.link, next_step=i.next_step,
                       from_model=i.from_model) for i in a.items],
        facts=[_fact(f) for f in a.facts],
        links=[LinkOut(label=label, href=href) for label, href in a.links],
        answered_by=a.answered_by, fallback_used=a.fallback_used, model=a.usage.model,
        dropped=len(a.drops), backfilled=a.backfilled,
    )  # fmt: skip


def build_assistant_router(auth: Auth) -> APIRouter:
    router = APIRouter(tags=["assistant"])
    SessionDep = Annotated[Session, Depends(auth.get_session, scope="function")]  # noqa: N806
    ScopeDep = Annotated[TenantScope, Depends(auth.get_tenant_scope)]  # noqa: N806
    Viewer = Annotated[User, Depends(auth.require_role(Role.VIEWER))]  # noqa: N806

    @router.post("/assistant/ask", response_model=AnswerOut)
    def ask(body: AskIn, user: Viewer, scope: ScopeDep, session: SessionDep) -> AnswerOut:
        """Answer one question about onboarding status. Read-only: it can't change anything.

        A usage cap answers 429 (with when it resets); a model that is down or blocked
        gets a plain answer built from the same facts, marked ``fallback_used``."""
        answer = engine.ask(session, scope, user, body.question)
        session.commit()
        return render(answer)

    @router.get("/clients/{client_id}/blockers", response_model=BlockersOut)
    def blockers(client_id: uuid.UUID, _user: Viewer, scope: ScopeDep,
                 session: SessionDep) -> BlockersOut:  # fmt: skip
        """The facts behind "what's blocking this client?", with no model involved."""
        client = service.get_client(session, scope, client_id)
        sheet = fx.build_client_blockers(session, scope, client)
        return BlockersOut(client=ClientRef(id=client.id, code=client.code, name=client.name),
                           blockers=[_fact(f) for f in sheet.blockers],
                           facts=[_fact(f) for f in sheet.facts])  # fmt: skip

    return router


__all__ = ["AnswerOut", "AskIn", "build_assistant_router", "render"]
