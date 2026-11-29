"""Signed-webhook subscribers (admin only; audited). The URL and the shared secret are
sealed with the file keys; the secret is generated here and shown once, when created."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from urllib.parse import urlsplit

from ai_platform_auth import Conflict, NotFound, TenantScope, User, audit
from sqlalchemy import select
from sqlalchemy.orm import Session

from claims_onboarding.ingestion.crypto import FileKeys
from claims_onboarding.ingestion.netguard import (
    SourceHostRefused,
    allowed_hosts,
    check_port,
    clean_host,
    resolve_checked,
)
from claims_onboarding.models import WebhookSubscription
from claims_onboarding.notify import events, sign

MAX_URL = 1000


def validate_url(url: str) -> str:
    """https (http only for hosts in ``ALLOWED_SOURCE_HOSTS``), no user info or fragment, and
    a host that resolves only to public addresses. Returns the host."""
    text = (url or "").strip()
    if len(text) > MAX_URL:
        raise SourceHostRefused("the URL is too long")
    parts = urlsplit(text)
    if parts.scheme not in ("https", "http"):
        raise SourceHostRefused("the URL must start with https://")
    if parts.username or parts.password or parts.fragment:
        raise SourceHostRefused("the URL must not contain a user name, password or fragment")
    try:
        port = parts.port
    except ValueError:
        raise SourceHostRefused("the URL's port isn't valid") from None
    host = clean_host(parts.hostname or "")
    if parts.scheme == "http" and host not in allowed_hosts():
        raise SourceHostRefused("http URLs are only for hosts listed in ALLOWED_SOURCE_HOSTS")
    resolve_checked(host, check_port(port, 443 if parts.scheme == "https" else 80))
    return host


def _events(requested: Sequence[str] | None) -> list[str]:
    chosen = list(dict.fromkeys(requested or events.EVENT_TYPES))
    bad = [e for e in chosen if e not in events.EVENT_TYPES]
    if bad or not chosen:
        raise Conflict(f"events must be some of: {', '.join(events.EVENT_TYPES)}")
    return chosen


def create(
    session: Session,
    scope: TenantScope,
    actor: User,
    keys: FileKeys,
    *,
    name: str,
    url: str,
    subscribed: Sequence[str] | None = None,
) -> tuple[WebhookSubscription, str]:
    name = name.strip()
    if not name:
        raise Conflict("a subscriber needs a name")
    if session.scalar(scope.apply(select(WebhookSubscription.id), WebhookSubscription)
                      .where(WebhookSubscription.name == name)) is not None:  # fmt: skip
        raise Conflict("a subscriber with this name exists")
    host = validate_url(url)
    secret = sign.new_secret()
    sub = WebhookSubscription(
        id=uuid.uuid4(), tenant_id=scope.tenant_id, name=name, host=host,
        credentials_enc=keys.seal({"url": url.strip(), "secret": secret}),
        events=_events(subscribed), enabled=True, created_by=actor.id,
    )  # fmt: skip
    session.add(sub)
    session.flush()
    audit(session, "claims.webhook.created", tenant_id=scope.tenant_id, user_id=actor.id,
          resource_type="webhook_subscription", resource_id=str(sub.id),
          details={"name": name, "host": host, "events": sub.events})  # fmt: skip
    return sub, secret


def get(session: Session, scope: TenantScope, sub_id: uuid.UUID) -> WebhookSubscription:
    sub = session.scalar(scope.apply(select(WebhookSubscription), WebhookSubscription)
                         .where(WebhookSubscription.id == sub_id))  # fmt: skip
    if sub is None:
        raise NotFound("subscriber not found")
    return sub


def listing(session: Session, scope: TenantScope) -> list[WebhookSubscription]:
    return list(session.scalars(scope.apply(select(WebhookSubscription), WebhookSubscription)
                                .order_by(WebhookSubscription.name)))  # fmt: skip


def update(session: Session, scope: TenantScope, actor: User, sub_id: uuid.UUID, *,
           enabled: bool | None = None, subscribed: Sequence[str] | None = None
           ) -> WebhookSubscription:  # fmt: skip
    sub = get(session, scope, sub_id)
    changed = []
    if enabled is not None and enabled != sub.enabled:
        sub.enabled = enabled
        changed.append("enabled")
    if subscribed is not None:
        sub.events = _events(subscribed)
        changed.append("events")
    session.flush()
    audit(session, "claims.webhook.updated", tenant_id=scope.tenant_id, user_id=actor.id,
          resource_type="webhook_subscription", resource_id=str(sub.id),
          details={"fields": changed})  # fmt: skip
    return sub
