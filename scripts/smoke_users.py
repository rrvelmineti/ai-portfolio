"""Create the dedicated users the post-deploy browser walk signs in as (owner database role).

    DATABASE_URL=<owner url> SMOKE_ANALYST_PASSWORD=... SMOKE_REVIEWER_PASSWORD=... \
    SMOKE_MANAGER_PASSWORD=... uv run python scripts/smoke_users.py

``smoke-analyst`` and ``smoke-reviewer`` are analysts and ``smoke-manager`` is a manager. They live
in the tenant ``DEMO_TENANT_SLUG`` names (the browser walk's own tenant, ``walk``) or, when it is
unset, in the synthetic ``demo`` tenant. They are NOT on the sign-in card (that lists guests only),
so visitors' per-guest AI caps are untouched. The passwords are made fresh for every run by the
workflow, and the reset that ends the run deletes any user the seed doesn't define, so these
accounts never outlive it. Prints names only, never a password."""

from __future__ import annotations

import sys
import uuid

from ai_platform_auth.audit import audit
from ai_platform_auth.models import Role, Tenant, User
from ai_platform_auth.passwords import hash_password
from ai_platform_common.config import get_env
from ai_platform_common.context import request_context
from ai_platform_common.db import database_url, get_engine, make_session_factory, session_scope
from ai_platform_demo.seed import DEMO_TENANT
from sqlalchemy import select

USERS = (
    ("smoke-analyst", Role.ANALYST, "SMOKE_ANALYST_PASSWORD"),
    ("smoke-reviewer", Role.ANALYST, "SMOKE_REVIEWER_PASSWORD"),
    ("smoke-manager", Role.MANAGER, "SMOKE_MANAGER_PASSWORD"),
)


def main() -> int:
    missing = [var for _, _, var in USERS if not get_env(var)]
    if missing:
        print(f"missing env vars: {', '.join(missing)}", file=sys.stderr)
        return 2
    engine = get_engine(database_url())
    try:
        with request_context(f"smoke-users-{uuid.uuid4()}"), session_scope(
                make_session_factory(engine)) as session:  # fmt: skip
            tenant = session.scalar(select(Tenant).where(Tenant.slug == DEMO_TENANT))
            if tenant is None:
                print(f"the {DEMO_TENANT} tenant doesn't exist yet", file=sys.stderr)
                return 2
            for name, role, var in USERS:
                user = session.scalar(select(User).where(User.tenant_id == tenant.id,
                                                         User.username == name))  # fmt: skip
                password_hash = hash_password(str(get_env(var)))
                if user is None:
                    user = User(id=uuid.uuid4(), tenant_id=tenant.id, username=name,
                                email=f"{name}@example.invalid", password_hash=password_hash,
                                role=role)  # fmt: skip
                    session.add(user)
                    session.flush()
                else:
                    user.password_hash, user.role, user.is_active = password_hash, role, True
                    user.failed_logins, user.locked_until = 0, None
                audit(
                    session,
                    "user.create",
                    tenant_id=tenant.id,
                    resource_type="user",
                    resource_id=str(user.id),
                    details={"username": name, "role": role.value, "source": "smoke_users"},
                )
                print(f"ready: {name} ({role.value})")
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
