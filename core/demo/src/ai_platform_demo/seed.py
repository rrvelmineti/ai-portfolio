"""The demo tenant and its users (shared by ``scripts/seed_demo.py`` and the nightly reset).

Passwords come only from env vars: DEMO_ADMIN_PASSWORD, DEMO_ANALYST_PASSWORD,
DEMO_VIEWER_PASSWORD and DEMO_REVIEWER_PASSWORD. The admin's is used only by CI jobs that
seed or reset; the hosted app never gets it (ADR 0008).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping

from ai_platform_auth.audit import audit
from ai_platform_auth.errors import WeakPassword
from ai_platform_auth.models import Role, Tenant, User
from ai_platform_auth.passwords import hash_password, validate_password
from ai_platform_common.config import get_env
from sqlalchemy import select
from sqlalchemy.orm import Session


def _tenant_slug() -> str:
    """The tenant the seed, the story and the reset work on: ``demo``, unless ``DEMO_TENANT_SLUG``
    names another. Only CI sets it, to give the post-deploy browser walk a tenant of its own that
    the public guests (who sign in as ``demo/...``) can neither see nor change."""
    slug = get_env("DEMO_TENANT_SLUG") or "demo"
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", slug):
        raise ValueError(f"DEMO_TENANT_SLUG is not a valid tenant slug: {slug!r}")
    return slug


DEMO_TENANT = _tenant_slug()
DEMO_USERS: list[tuple[str, Role, str]] = [
    ("demo-admin", Role.ADMIN, "DEMO_ADMIN_PASSWORD"),
    ("demo-analyst", Role.ANALYST, "DEMO_ANALYST_PASSWORD"),
    ("demo-viewer", Role.VIEWER, "DEMO_VIEWER_PASSWORD"),
    # A second analyst, so every approval request has at least two people who may decide
    # it (nobody may approve their own request).
    ("demo-reviewer", Role.ANALYST, "DEMO_REVIEWER_PASSWORD"),
    # A public guest who can make the manager decisions (sign-off, letters, accepting an
    # exception) but is not an admin: no users, sources or subscribers (ADR 0021).
    ("demo-manager", Role.MANAGER, "DEMO_MANAGER_PASSWORD"),
    # The owner's private rehearsal login: an analyst with an AI allowance of its own (usage.py).
    # Never on the sign-in card (landing.GUESTS), created only when its password is set.
    ("demo-rehearsal", Role.ANALYST, "DEMO_REHEARSAL_PASSWORD"),
]
# Optional so a deployment from before ADR 0021 keeps working: without the secret the user
# isn't created and the sign-in card lists no manager guest.
OPTIONAL_PASSWORD_VARS = frozenset({"DEMO_MANAGER_PASSWORD", "DEMO_REHEARSAL_PASSWORD"})


class SeedError(RuntimeError):
    """Missing or invalid seed configuration."""


def read_passwords(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Password per demo username, from env vars. Raises ``SeedError`` if a required one is
    missing or any set one breaks the password policy (the message names the variable, never
    the value); users whose optional variable is unset are left out."""
    missing = [var for _, _, var in DEMO_USERS
               if var not in OPTIONAL_PASSWORD_VARS and get_env(var, environ) is None]  # fmt: skip
    if missing:
        raise SeedError("missing env vars: " + ", ".join(missing))
    out: dict[str, str] = {}
    for name, _, var in DEMO_USERS:
        if (pw := get_env(var, environ)) is None:
            continue
        try:
            validate_password(str(pw))
        except WeakPassword as exc:  # name the variable; never the value
            raise SeedError(f"{var} is not acceptable: {exc}") from None
        out[name] = str(pw)
    return out


def seed(
    session: Session, passwords: Mapping[str, str], *, reset_passwords: bool = False
) -> list[str]:
    """Create the demo tenant and users. Returns a list of human-readable actions."""
    actions: list[str] = []
    tenant = session.scalar(select(Tenant).where(Tenant.slug == DEMO_TENANT))
    if tenant is None:
        tenant = Tenant(id=uuid.uuid4(), slug=DEMO_TENANT, name="Demo Tenant (synthetic)")
        session.add(tenant)
        session.flush()
        audit(session, "tenant.create", tenant_id=tenant.id,
              resource_type="tenant", resource_id=str(tenant.id),
              details={"slug": DEMO_TENANT, "source": "seed_demo"})  # fmt: skip
        actions.append(f"created tenant {DEMO_TENANT}")
    for username, role, _ in DEMO_USERS:
        if username not in passwords:
            continue
        user = session.scalar(
            select(User).where(User.tenant_id == tenant.id, User.username == username)
        )
        if user is None:
            user = User(
                id=uuid.uuid4(), tenant_id=tenant.id, username=username,
                email=f"{username}@example.com", password_hash=hash_password(passwords[username]),
                role=role,
            )  # fmt: skip
            session.add(user)
            session.flush()
            audit(session, "user.create", tenant_id=tenant.id,
                  resource_type="user", resource_id=str(user.id),
                  details={"username": username, "role": role.value,
                           "source": "seed_demo"})  # fmt: skip
            actions.append(f"created {username} ({role.value})")
        elif reset_passwords:
            # back to the seeded state: password, role, active, unlocked
            user.password_hash = hash_password(passwords[username])
            user.role = role
            user.is_active = True
            user.is_superadmin = False
            user.failed_logins = 0
            user.locked_until = None
            audit(session, "user.update", tenant_id=tenant.id,
                  resource_type="user", resource_id=str(user.id),
                  details={"password_reset": True, "source": "seed_demo"})  # fmt: skip
            actions.append(f"reset password for {username}")
        else:
            actions.append(f"kept existing {username}")
    return actions
