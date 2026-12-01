"""The recorded example answer shown when a visitor's AI allowance is used up (ADR 0023).

It is a real answer, not a mock-up: the replay of one question of the committed evaluation
(``docs/assistant-results.md``) against the evaluation's fixed example organisation, worded by
Gemini 3.5 Flash-Lite and passed through the same verifier as any live answer. The replay is
exact (cached model answers, no network), so a test regenerates it and fails if the committed
file differs. It says what it is: about the example organisation, not the visitor's data, and
recorded, not live.

    uv run python -m claims_onboarding.assistant.recorded --write
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from typing import Any

from ai_platform_auth import TenantScope
from sqlalchemy.orm import Session

from claims_onboarding.assistant import answer as engine
from claims_onboarding.assistant import evaluate as ev
from claims_onboarding.assistant.api import render
from claims_onboarding.synthetic.dictionary import DOCS_DIR

EXAMPLE_PATH = DOCS_DIR / "recorded-assistant-example.json"
QUESTION_ID = "c1"
ALIAS = "gemini-35-flash-lite"


def build_example(session: Session, scope: TenantScope) -> dict[str, Any]:
    """Replay the example question and shape it for the screen (no ids, no links: the example
    organisation's files aren't in the visitor's database)."""
    q = next(q for q in ev.QUESTIONS if q.id == QUESTION_ID)
    got = engine.ask(session, scope, None, q.text, gateway=ev.ReplayGateway(), alias=ALIAS,
                     cache=ev.JsonCache(), record=False)  # fmt: skip
    out = render(got).model_dump(mode="json")
    return {
        "question": q.text,
        "model": out["model"],
        "answered_by": out["answered_by"],
        "summary": out["summary"],
        "items": [
            {"text": i["text"], "facts": i["facts"], "next_step": i["next_step"]}
            for i in out["items"]
        ],  # fmt: skip
        "facts": [
            {"id": f["id"], "text": f["text"], "blocking": f["blocking"]} for f in out["facts"]
        ],  # fmt: skip
        "label": "Recorded example, not live and not about your data: a real answer from the "
        "evaluation's fixed example organisation, worded by Gemini 3.5 Flash-Lite and "
        "checked against its facts like any answer.",
        "source": "products/claims-onboarding/docs/assistant-results.md",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--write", action="store_true", help="write the committed file")
    args = parser.parse_args(argv)
    from ai_platform_auth import Role
    from ai_platform_auth.db import migrate as migrate_auth
    from ai_platform_auth.models import Tenant, User
    from ai_platform_auth.passwords import hash_password
    from ai_platform_common.testing import temporary_database, test_database_admin_url
    from ai_platform_guardrails.db import migrate as migrate_guardrails
    from ai_platform_observability.db import migrate as migrate_observability
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from claims_onboarding.assistant.evalworld import build_world
    from claims_onboarding.db import migrate as migrate_claims

    migrations = [migrate_auth, migrate_observability, migrate_guardrails, migrate_claims]
    with temporary_database(test_database_admin_url(), migrations, prefix="assistant_rec") as url:
        engine_ = create_engine(url)
        try:
            with sessionmaker(engine_)() as session:
                tenant = Tenant(id=uuid.uuid4(), slug="eval", name="Eval Org (synthetic)")
                session.add(tenant)
                session.flush()
                pw = hash_password("synthetic-eval-pass-1")
                users = [User(id=uuid.uuid4(), tenant_id=tenant.id, username=name,
                              email=f"{name}@example.test", password_hash=pw, role=role)
                         for name, role in (("analyst", Role.ANALYST), ("mgr1", Role.ADMIN),
                                            ("mgr2", Role.ADMIN))]  # fmt: skip
                session.add_all(users)
                session.flush()
                scope = TenantScope(tenant.id)
                build_world(session, scope, *users)
                example = build_example(session, scope)
        finally:
            engine_.dispose()
    text = json.dumps(example, indent=2, ensure_ascii=False) + "\n"
    if args.write:
        EXAMPLE_PATH.write_text(text, "utf-8")
        sys.stdout.write(f"wrote {EXAMPLE_PATH}\n")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
