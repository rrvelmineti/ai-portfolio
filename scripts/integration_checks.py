"""Live integration checks: each verified once with a test destination, then the same event again
to prove a duplicate is delivered once (QA, ADR 0027). Run by the integration-checks workflow.

    uv run python scripts/integration_checks.py [--summary FILE]

Checks (a check whose credentials are absent is reported SKIPPED, with the reason, never faked):

- **signed webhooks** to our own receiver, over real HTTP on the runner: one event delivered; the
  same delivery sent again after a lost answer is acted on once;
- **Slack** (``SLACK_WEBHOOK_URL``): one post; running delivery again posts nothing more;
- **GitHub workflow_dispatch** (``GITHUB_DISPATCH_TOKEN`` and repo): one dispatch of the
  throwaway target workflow, then exactly one run of it; delivery again dispatches nothing more;
- **HubSpot** (``HUBSPOT_TOKEN``): a synthetic company and deal are synced twice; the second sync
  updates the same two records and creates none; the records are then archived.

A scratch Postgres (``TEST_DATABASE_URL``) holds the outbox; nothing touches the demo's data.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import importlib.util
import json
import os
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ai_platform_auth import Role, TenantScope
from ai_platform_auth.db import migrate as migrate_auth
from ai_platform_auth.models import Tenant, User
from ai_platform_auth.passwords import hash_password
from ai_platform_common.context import request_context
from ai_platform_common.testing import temporary_database, test_database_admin_url
from ai_platform_guardrails.db import migrate as migrate_guardrails
from ai_platform_observability.db import migrate as migrate_observability
from claims_onboarding.crm import config as crm_config
from claims_onboarding.crm.hubspot import HubSpotClient, HubSpotError
from claims_onboarding.crm.snapshot import Snapshot
from claims_onboarding.crm.sync import Syncer
from claims_onboarding.db import migrate as migrate_claims
from claims_onboarding.demo_story import seed_story
from claims_onboarding.ingestion.crypto import FileKeys, HashKeys
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.ingestion.storage import LocalStore
from claims_onboarding.models import (
    ClaimsFile,
    FileStatus,
    OutboxEvent,
    OutboxStatus,
    WebhookSubscription,
)
from claims_onboarding.notify import events, subscriptions
from claims_onboarding.notify.config import NotifyConfig
from claims_onboarding.notify.delivery import Notifier
from claims_onboarding.notify.transport import HttpTransport, TransportError
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

ROOT = Path(__file__).resolve().parent


@dataclass
class Result:
    name: str
    status: str  # PASS | FAIL | SKIPPED
    detail: str


def _drill() -> Any:  # noqa: ANN401 - the recovery drill's Receiver, loaded from its path
    spec = importlib.util.spec_from_file_location("recovery_drill", ROOT / "recovery_drill.py")
    assert spec is not None and spec.loader is not None  # noqa: S101
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Counting(HttpTransport):
    """The real transport, counting what it posts per host."""

    def __init__(self) -> None:
        self.posts: dict[str, int] = {}

    def post(self, url: str, body: bytes, headers: dict[str, str], *, guard: bool,
             proxy: bool) -> int:  # fmt: skip
        host = url.split("/")[2]
        self.posts[host] = self.posts.get(host, 0) + 1
        return super().post(url, body, headers, guard=guard, proxy=proxy)


def due_again(factory: sessionmaker[Session]) -> None:
    with factory() as s:
        for r in s.scalars(select(OutboxEvent).where(OutboxEvent.status == OutboxStatus.PENDING)):
            r.next_attempt_at = datetime.now(UTC)
        s.commit()


def check_webhooks(factory: sessionmaker[Session], keys: FileKeys, scope: TenantScope,
                   admin: User) -> Result:  # fmt: skip
    drill = _drill()
    os.environ["ALLOWED_SOURCE_HOSTS"] = "127.0.0.1"
    receiver = drill.Receiver(drill.free_port())
    with factory() as s:
        sub, secret = subscriptions.create(
            s, scope, admin, keys, name="check", url=f"http://127.0.0.1:{receiver.port}/hook"
        )
        sub_id = sub.id
        first_id = events.emit_ping(s, scope, sub)
        s.commit()
    live = receiver.start(secret)
    try:
        notifier = Notifier(factory, file_keys=keys, transport=HttpTransport(),
                            sleep=lambda _s: None, spawn=lambda fn: None)  # fmt: skip
        sent = notifier.deliver([first_id])  # only this event: the story's own are not ours
        first = dict(live.state.stats)
        if sent != {"sent": 1, "retry": 0, "dead": 0} or first["received"] != 1:
            return Result("signed webhooks", "FAIL", f"first delivery: {sent} {first}")

        class LostAnswer(HttpTransport):
            posts = 0

            def post(self, url: str, body: bytes, headers: dict[str, str], *, guard: bool,
                     proxy: bool) -> int:  # fmt: skip
                LostAnswer.posts += 1
                status = super().post(url, body, headers, guard=guard, proxy=proxy)
                if LostAnswer.posts == 1:
                    raise TransportError("timeout")
                return status

        with factory() as s:
            row = s.get(WebhookSubscription, sub_id)
            if row is None:
                return Result("signed webhooks", "FAIL", "the subscriber disappeared")
            second_id = events.emit_ping(s, scope, row)
            s.commit()
        again = Notifier(factory, file_keys=keys, transport=LostAnswer(), sleep=lambda _s: None,
                         spawn=lambda fn: None).deliver([second_id])  # fmt: skip
        stats = dict(live.state.stats)
        ok = (
            again["sent"] == 1
            and LostAnswer.posts == 2
            and stats == {"received": 2, "duplicates_ignored": 1}
        )
        detail = (
            f"event 1 delivered once ({first}); event 2 sent {LostAnswer.posts} times after "
            f"a lost answer, receiver counted {stats}"
        )
        return Result("signed webhooks", "PASS" if ok else "FAIL", detail)
    finally:
        receiver.stop()


def github_runs(transport: HttpTransport, cfg: NotifyConfig) -> list[dict[str, Any]]:
    url = (
        f"https://api.github.com/repos/{cfg.github_repo}/actions/workflows/"
        f"{cfg.github_workflow}/runs?event=workflow_dispatch&per_page=30"
    )
    response = transport.request("GET", url, None, {
        "Accept": "application/vnd.github+json", "Authorization": f"Bearer {cfg.github_token}",
        "User-Agent": "claims-onboarding", "X-GitHub-Api-Version": "2022-11-28"},
        guard=False, proxy=True)  # fmt: skip
    runs: list[dict[str, Any]] = json.loads(response.body or b"{}").get("workflow_runs", [])
    return runs


def check_slack_and_github(factory: sessionmaker[Session], keys: FileKeys, scope: TenantScope,
                           file: ClaimsFile, cfg: NotifyConfig) -> list[Result]:  # fmt: skip
    out: list[Result] = []
    if not cfg.slack_enabled:
        out.append(
            Result(
                "Slack incoming webhook",
                "SKIPPED",
                "SLACK_WEBHOOK_URL is not set (or is not a hooks.slack.com URL)",
            )
        )
    if not cfg.github_enabled:
        out.append(
            Result(
                "GitHub workflow_dispatch",
                "SKIPPED",
                "GITHUB_DISPATCH_TOKEN / repo / workflow are not set",
            )
        )
    if not (cfg.slack_enabled or cfg.github_enabled):
        return out
    transport = Counting()
    marker = str(file.id)
    before = (
        len([r for r in github_runs(transport, cfg) if marker in json.dumps(r)])
        if cfg.github_enabled
        else 0
    )  # runs of the target already carrying this id
    with factory() as s:
        ids = events.emit(s, scope, events.ISSUES_SENT, file, cfg)
        s.commit()
    transport = Counting()
    notifier = Notifier(factory, file_keys=keys, config=cfg, transport=transport,
                        sleep=lambda _s: None, spawn=lambda fn: None)  # fmt: skip
    counts = notifier.deliver(ids)
    due_again(factory)
    again = notifier.deliver(ids)  # the same event again: it is already sent, nothing is resent
    with factory() as s:
        rows = {r.destination: r for r in s.scalars(select(OutboxEvent).where(
            OutboxEvent.id.in_(ids)))}  # fmt: skip
    if cfg.slack_enabled:
        posts = transport.posts.get("hooks.slack.com", 0)
        ok = rows["slack"].status == OutboxStatus.SENT and posts == 1
        out.append(
            Result(
                "Slack incoming webhook",
                "PASS" if ok else "FAIL",
                f"delivered {counts}; posts to Slack after delivering twice: {posts}",
            )
        )
    if cfg.github_enabled:
        posts = transport.posts.get("api.github.com", 0)
        runs: list[dict[str, Any]] = []
        for _ in range(12):  # the dispatched run appears within a few seconds
            time.sleep(5)
            runs = [r for r in github_runs(transport, cfg) if marker in json.dumps(r)]
            if len(runs) > before:
                break
        new_runs = len(runs) - before  # runs this event caused
        ok = rows["github"].status == OutboxStatus.SENT and posts == 1 and new_runs == 1
        url = runs[0].get("html_url") if runs else "none found"
        out.append(
            Result(
                "GitHub workflow_dispatch",
                "PASS" if ok else "FAIL",
                f"first round {counts}, second round {again}; dispatches after delivering "
                f"twice: {posts}; new runs of the target for this event: {new_runs} ({url}); "
                f"row {rows['github'].status} after {rows['github'].attempts} attempt(s), "
                f"last error {rows['github'].last_error}",
            )
        )
    return out


def check_hubspot() -> Result:
    token = (os.environ.get("HUBSPOT_TOKEN") or "").strip()
    if not token:
        return Result("HubSpot", "SKIPPED", "HUBSPOT_TOKEN is not set")
    cfg = crm_config.load()
    client = HubSpotClient(token, HttpTransport())
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    code = f"ICHK{stamp}"
    snap = Snapshot(external_id=f"integration-check:{code}", client_code=code,
                    client_name=f"Integration check {stamp} (synthetic)", has_deal=True,
                    stage=cfg.stage_labels[0], live_reached=False, row_count=100,
                    open_blockers=1, last_event_at=datetime.now(UTC),
                    link="https://example.test/ui/intake")  # fmt: skip
    syncer = Syncer(client, cfg)
    created: list[tuple[str, str]] = []

    def found() -> tuple[dict[str, str], dict[str, str]]:
        """HubSpot ids by exact external id. Read-by-id is consistent right after a write
        (the search index is not: it lags by seconds)."""
        companies = client.batch_read("companies", cfg.company_code, [code], [cfg.company_code])
        deals = client.batch_read("deals", cfg.deal_external_id, [snap.external_id],
                                  [cfg.deal_external_id])  # fmt: skip
        return ({k: v["id"] for k, v in companies.items()}, {k: v["id"] for k, v in deals.items()})

    try:
        first = syncer.sync([snap])
        companies_1, deals_1 = found()
        created = [("companies", i) for i in companies_1.values()]
        created += [("deals", i) for i in deals_1.values()]
        second = syncer.sync([snap])  # the same event again
        companies_2, deals_2 = found()
        created += [("companies", i) for i in companies_2.values()]
        created += [("deals", i) for i in deals_2.values()]
        same = companies_1 == companies_2 and deals_1 == deals_2  # same HubSpot ids, none new
        one_each = len(companies_1) == 1 and len(deals_1) == 1
        detail = (
            f"first sync {first}; second sync {second}; read back by id after each: "
            f"{len(companies_1)}/{len(deals_1)} company/deal, then {len(companies_2)}/"
            f"{len(deals_2)}; same HubSpot ids both times: {same}"
        )
        return Result("HubSpot", "PASS" if same and one_each else "FAIL", detail)
    except HubSpotError as exc:
        return Result("HubSpot", "FAIL", f"HubSpot answered with {exc.code} ({exc.status})")
    finally:
        for object_type, object_id in set(created):  # leave the test account as it was
            with contextlib.suppress(HubSpotError):
                client.call("DELETE", f"/crm/v3/objects/{object_type}/{object_id}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--summary", type=Path, help="write the markdown table here")
    args = parser.parse_args(argv)
    migrations = [migrate_auth, migrate_observability, migrate_guardrails, migrate_claims]
    results: list[Result] = []
    with temporary_database(test_database_admin_url(), migrations, prefix="icheck") as url, \
            tempfile.TemporaryDirectory() as tmp:  # fmt: skip
        engine = create_engine(url)
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        keys = FileKeys.from_env({"CLAIMS_FILE_KEYS": Fernet.generate_key().decode()})
        ing = Ingestion(
            store=LocalStore(Path(tmp) / "store"),
            file_keys=keys,
            hash_keys=HashKeys.from_env({"CLAIMS_HASH_KEYS": "check-" + "x" * 40}),
        )
        with request_context(f"icheck-{uuid.uuid4()}"), factory() as session:
            tenant = Tenant(id=uuid.uuid4(), slug="demo", name="Demo (synthetic)")
            session.add(tenant)
            session.flush()
            pw = hash_password("check-pass-" + "x" * 12)
            for name, role in (("demo-admin", Role.ADMIN), ("demo-analyst", Role.ANALYST),
                               ("demo-reviewer", Role.ANALYST)):  # fmt: skip
                session.add(
                    User(
                        id=uuid.uuid4(),
                        tenant_id=tenant.id,
                        username=name,
                        email=f"{name}@example.test",
                        password_hash=pw,
                        role=role,
                    )
                )
            session.flush()
            seed_story(session, ing)
            session.execute(delete(OutboxEvent))  # the story queued its own events: not ours
            session.commit()
            scope = TenantScope(tenant.id)
            admin = session.scalar(select(User).where(User.username == "demo-admin"))
            file = session.scalar(select(ClaimsFile).where(
                ClaimsFile.status == FileStatus.ISSUES_SENT))  # fmt: skip
            if admin is None or file is None:
                print("setup failed: no admin or no issues_sent file in the story")  # noqa: T201
                return 2
            session.expunge_all()
        # HubSpot is checked on its own (check_hubspot); these checks must never queue a sync
        cfg = dataclasses.replace(NotifyConfig.from_env(), hubspot_token=None, hubspot_tenant=None)
        results.append(check_webhooks(factory, keys, scope, admin))
        results += check_slack_and_github(factory, keys, scope, file, cfg)
        engine.dispose()
    results.append(check_hubspot())
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"## Integration checks, {stamp}", "", "| Check | Result | Detail |", "|---|---|---|"]
    lines += [f"| {r.name} | **{r.status}** | {r.detail} |" for r in results]
    text = "\n".join(lines) + "\n"
    print(text)  # noqa: T201
    if args.summary:
        args.summary.write_text(text, "utf-8")
    return 1 if any(r.status == "FAIL" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
