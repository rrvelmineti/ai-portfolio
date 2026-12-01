"""Count **every** AI call a hosted demo makes against the demo's caps (ADR 0008).

``/demo/ask`` reserves its own call (``ask.py``). Other calls go through the gateway from
deeper in the code: the claims app's mapping and rule suggestions, and the LLM injection
classifier, which the light profile asks about every chat input. ``install_metering``
hooks the gateway so each of those completions:

1. **before it runs**, needs a free provider with enough of today's token budget for an
   estimate of the call, and is counted against the per-user daily, global daily and
   global monthly call caps (``reserve_ai_call``); a cap raises ``DemoLimitReached``
   (a ``CallRefused``), so nothing is sent and the visitor sees "Demo limit reached";
2. **after it answers**, adds the tokens it used to that provider's daily budget.

Calls marked ``metadata={"demo_reserved": True}`` were already counted by their caller and
are skipped. Embeddings aren't counted: they have no token usage to report, and Gemini's
own per-minute limit applies (retrieval then steps aside, see the mapping pipeline).
"""

from __future__ import annotations

import uuid

from ai_platform_common.context import current
from ai_platform_gateway import hooks
from sqlalchemy.orm import Session, sessionmaker

from ai_platform_demo.usage import (
    UsageCaps,
    add_tokens,
    is_rehearsal_user,
    providers_with_budget,
    reserve_ai_call,
)

FREE_PROVIDERS = ["gemini", "groq"]
GUARD_OVERHEAD_TOKENS = 300  # standing instructions and canary the guard adds
SYSTEM_USER = uuid.UUID(int=0)  # calls with no signed-in user (none expected on the demo)

_installed: list[tuple[hooks.PreCallHook, hooks.CallHook]] = []


def estimate(pre: hooks.PreCall) -> int:
    """A generous upper estimate of a call's tokens (about 3 characters per token)."""
    return pre.input_chars // 3 + GUARD_OVERHEAD_TOKENS + pre.max_tokens


def install_metering(session_factory: sessionmaker[Session], caps: UsageCaps) -> None:
    """Hook the gateway (replacing an earlier installation, so it's safe to call again)."""

    def before(pre: hooks.PreCall) -> None:
        if pre.metadata.get("demo_reserved"):
            return
        ctx = current()
        user_id = ctx.user_id if ctx is not None and ctx.user_id else SYSTEM_USER
        with session_factory() as session, session.begin():
            providers_with_budget(session, FREE_PROVIDERS, caps, estimate(pre))
            reserve_ai_call(
                session, user_id, caps, rehearsal=is_rehearsal_user(session, user_id, caps)
            )

    def after(record: hooks.CallRecord) -> None:
        if (record.operation != "complete" or record.status != "ok" or not record.provider
                or record.metadata.get("demo_reserved")):  # fmt: skip
            return
        used = (record.input_tokens or 0) + (record.output_tokens or 0)
        with session_factory() as session, session.begin():
            add_tokens(session, record.provider, used)

    uninstall_metering()
    hooks.before_call.append(before)
    hooks.on_call_complete.append(after)
    _installed.append((before, after))


def uninstall_metering() -> None:
    while _installed:
        before, after = _installed.pop()
        if before in hooks.before_call:
            hooks.before_call.remove(before)
        if after in hooks.on_call_complete:
            hooks.on_call_complete.remove(after)
