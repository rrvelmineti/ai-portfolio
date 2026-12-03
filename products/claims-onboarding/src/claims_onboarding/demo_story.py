"""A ready-made story in the demo tenant, for a local walkthrough video
(``scripts/seed_walkthrough.py``; ``docs/demo-walkthrough.md``).

What it creates (all synthetic):

- the dictionary and the 10 development clients (no files), plus held-out client 12;
- **client 12** (Mutuelle des Lilas, French headers, held out): week 1 uploaded and
  masked, ready for AI mapping;
- **client 2** (Cedar Valley Health): week 1 mapped from its answer key by demo-analyst,
  rules run, blocker failures, so it's at ``issues_sent``;
- **client 5** (Harbor Health Plan): a corrected week 1 (the rows with planted errors
  removed), mapped by demo-analyst, rules run with no blocker failures, so it's at
  ``ready_for_signoff``. demo-analyst can't sign it off (sign-off is manager-only, and
  four-eyes bars whoever approved the mappings); demo-admin can;
- **one pending AI rule suggestion**: the backwards rule "paid_date not after
  service_date" as an ``ai`` draft, which flags almost every row of client 2's file and
  shows as "suspicious: review carefully".

- **client 7** (Bluewater Benefits), the recurring story: onboarded and live, a second
  accepted file (baseline of two), then a clean file the system **auto-accepted** and a file
  with one new column that is an **exception** waiting for an analyst to approve the new
  mapping and a manager to accept. No model is called to build it.

Idempotent: if client 12 already exists the story is left alone, unless ``reset`` (which
clears the tenant's claims data first).
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from ai_platform_auth import TenantScope
from ai_platform_auth.models import Tenant, User
from ai_platform_demo.seed import DEMO_TENANT
from sqlalchemy import select
from sqlalchemy.orm import Session

from claims_onboarding import service
from claims_onboarding.ingestion import pipeline
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.ingestion.sources import IncomingFile
from claims_onboarding.letters import service as letters
from claims_onboarding.models import ClaimsFile, Client, FileStatus, RuleKind
from claims_onboarding.rules import service as rules
from claims_onboarding.synthetic.dictionary import HELDOUT_DIR, SYNTHETIC_DIR
from claims_onboarding.synthetic.formats import read, write
from claims_onboarding.synthetic.generate import money
from claims_onboarding.synthetic.profiles import CLIENTS, HELDOUT_CLIENTS
from claims_onboarding.synthetic.profiles import Client as Profile
from claims_onboarding.synthetic.seed import clear_demo_claims, seed_demo_claims

ANALYST, REVIEWER, ADMIN = "demo-analyst", "demo-reviewer", "demo-admin"
STORY_CLIENT = 12  # the marker: if it exists, the story has been seeded


class StoryError(RuntimeError):
    """The demo tenant or its users aren't there yet (run scripts/seed_demo.py first)."""


@dataclass
class Story:
    tenant: Tenant
    scope: TenantScope
    users: dict[str, User]
    files: dict[str, ClaimsFile]


def _entry(root: Any, client: int, week: int = 1) -> dict[str, Any]:  # noqa: ANN401 - a Path
    manifest = json.loads((root / "manifest.json").read_text("utf-8"))
    return next(e for e in manifest["files"] if e["client"] == client and e["week"] == week)


def _client(session: Session, scope: TenantScope, actor: User, profile: Profile) -> Client:
    client = session.scalar(scope.apply(select(Client), Client).where(Client.code == profile.code))
    if client is None:
        client = service.create_client(session, scope, actor, code=profile.code,
                                       name=f"{profile.name} (synthetic)")  # fmt: skip
    client.date_format, client.amount_style = profile.date_format, profile.amount_style
    session.flush()
    return client


def _ingest(session: Session, s: Story, ing: Ingestion, client: Client, name: str,
            data: bytes) -> ClaimsFile:  # fmt: skip
    analyst = s.users[ANALYST]
    incoming = IncomingFile(name, data, "upload", analyst.id)
    result = pipeline.ingest(session, s.scope, analyst, client.id, incoming, ing)
    if result.file is None:  # pragma: no cover - the synthetic files are valid
        raise StoryError(f"{name} was rejected: {result.intake.reasons}")
    service.transition(session, s.scope, analyst, result.file.id, FileStatus.MASKED)
    return result.file


def _map_and_review(session: Session, s: Story, file: ClaimsFile, root: Any,  # noqa: ANN401
                    entry: dict[str, Any]) -> None:  # fmt: skip
    """Mappings from the answer key, suggested and approved by demo-analyst."""
    analyst = s.users[ANALYST]
    key = json.loads((root / entry["mapping_key"]["path"]).read_text("utf-8"))
    targets = {c["header"]: c["target"] for c in key["columns"]}
    service.transition(session, s.scope, analyst, file.id, FileStatus.MAPPED)
    for column in service.file_columns(session, s.scope, file.id):
        if targets.get(column.header) in (None, "unmapped"):  # a column outside the dictionary
            continue
        m = service.suggest_mapping(session, s.scope, analyst, file.id, file_column_id=column.id,
                                    target_field=targets[column.header])  # fmt: skip
        service.decide_mapping(session, s.scope, analyst, m.id, approve=True)
    service.transition(session, s.scope, analyst, file.id, FileStatus.UNDER_REVIEW)


def corrected_file(profile: Profile, entry: dict[str, Any]) -> tuple[str, bytes]:
    """The client's week 1 with every row that has a planted error removed: a "corrected
    resubmission" with no rule failures."""
    data = (SYNTHETIC_DIR / entry["path"]).read_bytes()
    headers, rows = read(profile.fmt, data)
    errors = json.loads((SYNTHETIC_DIR / entry["error_key"]["path"]).read_text("utf-8"))
    bad = {e["row"] for e in errors["errors"]}
    clean = [r for n, r in enumerate(rows, 1) if n not in bad]
    footer = None
    if profile.fmt.footer_total:  # keep the "TOTAL" row, re-totalled over the kept rows
        key = json.loads((SYNTHETIC_DIR / entry["mapping_key"]["path"]).read_text("utf-8"))
        targets = [c["target"] for c in key["columns"]]
        billed = targets.index("billed_amount")
        cents = sum(round(float(r[billed].replace("$", "").replace(",", "")) * 100) for r in clean)
        footer = ["TOTAL" if j == 0 else (money(cents, "plain") if j == billed else "")
                  for j in range(len(headers))]  # fmt: skip
    stem, ext = entry["path"].rsplit("/", 1)[1].rsplit(".", 1)
    return f"{stem}-corrected.{ext}", write(profile.fmt, headers, clean, footer)


@contextmanager
def _auto_accept_for(tenant_slug: str) -> Iterator[None]:
    """The story's auto-accepted file needs the tenant's auto-accept switch (default-off)."""
    before = os.environ.get("RECURRING_AUTO_ACCEPT_TENANTS")
    os.environ["RECURRING_AUTO_ACCEPT_TENANTS"] = tenant_slug
    try:
        yield
    finally:
        if before is None:
            os.environ.pop("RECURRING_AUTO_ACCEPT_TENANTS", None)
        else:
            os.environ["RECURRING_AUTO_ACCEPT_TENANTS"] = before


def _recurring_story(session: Session, s: Story, ing: Ingestion) -> None:
    """Client 7 live with a baseline of two accepted files, one clean file auto-accepted and
    one exception left waiting. Built with the evaluation world's recorder gateway, so no
    model is called and the demo's usage caps are untouched."""
    from claims_onboarding.recurring.evalworld import World
    from claims_onboarding.synthetic.recurring import RECURRING_DIR, SCENARIOS

    with _auto_accept_for(s.tenant.slug):
        world = World(session, s.scope, ing, s.users[ANALYST], s.users[ADMIN])
        try:
            profile = SCENARIOS[-1].client  # Bluewater Benefits
            client, _ = world.onboard(profile)
            world.week2(profile, client, corrected=True)
            for scenario in sorted(
                (x for x in SCENARIOS if x.code == profile.code and x.week < 5),
                key=lambda x: -x.week,
            ):  # clean week 4, then week 3 (new column)
                path = RECURRING_DIR / profile.slug / f"week{scenario.week}{profile.fmt.extension}"
                s.files[scenario.id] = world.ingest(client, path.name, path.read_bytes())
        finally:
            world.close()


def seed_story(session: Session, ing: Ingestion, *, reset: bool = False,
               tenant_slug: str = DEMO_TENANT) -> dict[str, str]:  # fmt: skip
    """Create the walkthrough story (see the module docstring). The caller commits."""
    tenant = session.scalar(select(Tenant).where(Tenant.slug == tenant_slug))
    if tenant is None:
        raise StoryError(f"tenant {tenant_slug!r} not found: run scripts/seed_demo.py first")
    scope = TenantScope(tenant.id)
    users = {u.username: u for u in session.scalars(select(User).where(
        User.tenant_id == tenant.id, User.username.in_([ANALYST, REVIEWER, ADMIN])))}  # fmt: skip
    if missing := {ANALYST, REVIEWER, ADMIN} - set(users):
        raise StoryError(f"demo users missing: {sorted(missing)}; run scripts/seed_demo.py")
    mdl = next(c for c in HELDOUT_CLIENTS if c.number == STORY_CLIENT)
    exists = session.scalar(scope.apply(select(Client.id), Client).where(Client.code == mdl.code))
    if exists is not None and not reset:
        return {"story": "already seeded (use --reset to rebuild it)"}
    if reset:
        clear_demo_claims(session, tenant.id)
    seed_demo_claims(session, tenant_slug, files=False)
    s = Story(tenant, scope, users, {})
    analyst = users[ANALYST]
    profiles = {c.number: c for c in CLIENTS}

    # client 12: uploaded and masked, ready for AI mapping (on camera)
    e12 = _entry(HELDOUT_DIR, STORY_CLIENT)
    c12 = _client(session, scope, analyst, mdl)
    s.files["client12"] = _ingest(session, s, ing, c12, e12["path"].rsplit("/", 1)[1],
                                  (HELDOUT_DIR / e12["path"]).read_bytes())  # fmt: skip

    # client 2: mapped, rules run, blocker failures -> issues_sent
    e2 = _entry(SYNTHETIC_DIR, 2)
    c2 = _client(session, scope, analyst, profiles[2])
    f2 = _ingest(session, s, ing, c2, e2["path"].rsplit("/", 1)[1],
                 (SYNTHETIC_DIR / e2["path"]).read_bytes())  # fmt: skip
    _map_and_review(session, s, f2, SYNTHETIC_DIR, e2)
    summary2 = rules.run_rules(session, scope, analyst, f2.id, ing.file_keys)
    if summary2["recommended_status"] != FileStatus.ISSUES_SENT:  # pragma: no cover
        raise StoryError("client 2's file no longer fails a blocker rule")
    # the issue letter: drafted by the analyst, approved by the manager, who wrote none of it
    letters.draft(session, scope, analyst, f2.id)
    letters.approve(session, scope, users[ADMIN], f2.id)
    s.files["client2"] = f2

    # client 5: a corrected file, clean -> ready_for_signoff (mappings approved by analyst)
    e5 = _entry(SYNTHETIC_DIR, 5)
    c5 = _client(session, scope, analyst, profiles[5])
    name5, data5 = corrected_file(profiles[5], e5)
    f5 = _ingest(session, s, ing, c5, name5, data5)
    _map_and_review(session, s, f5, SYNTHETIC_DIR, e5)
    summary5 = rules.run_rules(session, scope, analyst, f5.id, ing.file_keys)
    if summary5["recommended_status"] != FileStatus.READY_FOR_SIGNOFF:  # pragma: no cover
        raise StoryError("client 5's corrected file still fails a blocker rule")
    service.transition(session, scope, analyst, f5.id, FileStatus.READY_FOR_SIGNOFF)
    s.files["client5"] = f5

    _recurring_story(session, s, ing)

    # one pending AI suggestion: the backwards paid_date rule (suspicious on client 2)
    rules.draft_rule(session, scope, analyst, field="paid_date", type_="not_after",
                     params={"field": "service_date"}, severity="warning", kind=RuleKind.AI,
                     model="gemini-3.5-flash-lite")  # fmt: skip
    session.flush()
    return {name: str(f.id) for name, f in s.files.items()} | {
        "client2_status": str(f2.status), "client5_status": str(f5.status),
        "client12_status": str(s.files["client12"].status),
    }  # fmt: skip


__all__ = ["StoryError", "corrected_file", "seed_story"]
