"""HubSpot sync (Phase 7b; ADR 0018) against an in-memory HubSpot: idempotent upserts, the
stage for every file status, a deal that never leaves Live, 429 backoff, no row data or PII in
anything sent, the token never in logs or storage, reconcile fixing drift, default-deny and
tenant isolation."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Any

import pytest
from ai_platform_auth.models import AuditLog
from claims_onboarding import service
from claims_onboarding.app import create_app
from claims_onboarding.crm import __main__ as crm_cli
from claims_onboarding.crm import config as crm_config
from claims_onboarding.crm import setup as crm_setup
from claims_onboarding.crm import snapshot
from claims_onboarding.crm.config import CrmConfigError
from claims_onboarding.crm.events import emit_sync
from claims_onboarding.crm.hubspot import HubSpotClient, HubSpotError
from claims_onboarding.crm.sync import Syncer
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.letters import service as letters
from claims_onboarding.models import (
    ClaimsFile,
    Destination,
    FileStatus,
    OutboxEvent,
    OutboxStatus,
)
from claims_onboarding.notify.config import NotifyConfig
from claims_onboarding.notify.delivery import Notifier
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, Org
from .hubspot_fake import FakeHubSpot
from .letter_helpers import at_rules_run, original_pii_values, week1_entries
from .test_letters import blocker_file
from .test_service import _client, _file, _sha

CFG = crm_config.load()
STATUS_STAGE = {
    "received": "Received", "masked": "Mapping", "mapped": "Mapping", "under_review": "Mapping",
    "rules_run": "Mapping", "issues_sent": "Issues sent",
    "ready_for_signoff": "Ready for sign-off", "live": "Live",
}  # fmt: skip
ALLOWED_DEAL_PROPS = {
    "dealname", "pipeline", "dealstage", "claims_row_count", "claims_open_blockers",
    "claims_last_event_at", "claims_link",
}  # fmt: skip


@pytest.fixture
def hub() -> FakeHubSpot:
    return FakeHubSpot()


@pytest.fixture
def enabled(monkeypatch: pytest.MonkeyPatch, org_a: Org) -> None:
    """HubSpot on for tenant A only."""
    monkeypatch.setenv("HUBSPOT_TOKEN", FakeHubSpot.token)
    monkeypatch.setenv("HUBSPOT_TENANT", org_a.tenant.slug)
    monkeypatch.setenv("APP_BASE_URL", "https://claims.example.org")
    for name in ("SLACK_WEBHOOK_URL", "GITHUB_DISPATCH_TOKEN"):
        monkeypatch.delenv(name, raising=False)


def notifier(factory: sessionmaker[Session], ingestion: Ingestion, hub: FakeHubSpot,
             sleeps: list[float] | None = None) -> Notifier:  # fmt: skip
    return Notifier(factory, file_keys=ingestion.file_keys, crm_requester=hub,
                    sleep=(sleeps if sleeps is not None else []).append,
                    spawn=lambda fn: None)  # fmt: skip


def client_hub(hub: FakeHubSpot, sleeps: list[float] | None = None) -> HubSpotClient:
    return HubSpotClient(hub.token, hub, sleep=(sleeps if sleeps is not None else []).append)


def ready(hub: FakeHubSpot) -> Syncer:
    """A HubSpot with the pipeline and properties set up, and a syncer on it."""
    crm_setup.run(client_hub(hub), CFG, prune_default_stages=True)
    hub.seen.clear()
    return Syncer(client_hub(hub), CFG)


def snaps(session: Session, org: Org, code: str | None = None) -> list[snapshot.Snapshot]:
    ids = None
    if code is not None:
        ids = [c.id for c in service.list_clients(session, org.scope) if c.code == code]
    return snapshot.for_clients(session, org.scope, ids, CFG, "https://claims.example.org")


def pending(session: Session, org: Org | None = None) -> list[OutboxEvent]:
    session.expire_all()
    stmt = select(OutboxEvent).where(OutboxEvent.destination == Destination.HUBSPOT)
    if org is not None:
        stmt = stmt.where(OutboxEvent.tenant_id == org.tenant.id)
    return list(session.scalars(stmt))


# ---------------------------------------------------------------- config


def test_the_shipped_mapping_loads_and_covers_every_status() -> None:
    assert CFG.pipeline_label == "Implementation" and CFG.final_stage == "Live"
    assert CFG.stage_labels == ["Received", "Mapping", "Issues sent", "Ready for sign-off", "Live"]
    assert {s.value for s in FileStatus} == set(CFG.status_to_stage)
    assert len(CFG.deal_properties) + 1 <= 10  # HubSpot Free allows ten custom properties


SHIPPED = Path(crm_config.__file__).with_name("hubspot.yaml").read_text("utf-8")


@pytest.mark.parametrize(("old", "new"), [
    ("  received: Received\n", "  received: Nowhere\n"),  # a status mapped to no stage
    ("  live: Live\n", ""),  # a status with no mapping
    ("final_stage: Live", "final_stage: Nowhere"),
    ("  - {label: Live, probability: 1.0, closed: true}\n", ""),  # a stage the mapping names
    ("claims_row_count", "claims_link"),  # two properties with one name
    ("claims_row_count", "Row Count"),  # not a HubSpot property name
])  # fmt: skip
def test_a_bad_mapping_is_refused(tmp_path: Path, old: str, new: str) -> None:
    assert old in SHIPPED
    bad = tmp_path / "bad.yaml"
    bad.write_text(SHIPPED.replace(old, new, 1))
    with pytest.raises(CrmConfigError):
        crm_config.load(bad)


def test_a_missing_or_unreadable_mapping_is_refused(tmp_path: Path) -> None:
    with pytest.raises(CrmConfigError, match="can't read"):
        crm_config.load(tmp_path / "missing.yaml")
    junk = tmp_path / "junk.yaml"
    junk.write_text("- not\n- a mapping\n")
    with pytest.raises(CrmConfigError, match="can't read"):
        crm_config.load(junk)


def test_the_mapping_can_be_replaced_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom = tmp_path / "custom.yaml"
    custom.write_text(SHIPPED.replace("label: Implementation", "label: Onboarding"))
    monkeypatch.setenv("HUBSPOT_CONFIG", str(custom))
    assert crm_config.load().pipeline_label == "Onboarding"


# ---------------------------------------------------------------- stages


@pytest.mark.parametrize("status", list(STATUS_STAGE))
def test_every_file_status_maps_to_its_stage(
    session: Session, org_a: Org, hub: FakeHubSpot, status: str
) -> None:
    file = _file(session, org_a, _client(session, org_a, "HP"))
    file.status = status
    session.flush()
    syncer = ready(hub)
    syncer.sync(snaps(session, org_a))
    assert hub.deal_stage(f"{org_a.tenant.slug}:HP") == STATUS_STAGE[status]


def test_a_client_with_no_file_is_a_company_only(
    session: Session, org_a: Org, hub: FakeHubSpot
) -> None:
    _client(session, org_a, "NEW")
    result = ready(hub).sync(snaps(session, org_a))
    assert (result.companies, result.deals) == (1, 0) and hub.deals == {}
    assert hub.companies["NEW"]["properties"]["name"] == "Northwind Health Plan (synthetic)"


# ---------------------------------------------------------------- idempotence and fields


def test_repeats_update_one_company_and_one_deal(
    session: Session, org_a: Org, hub: FakeHubSpot
) -> None:
    file = _file(session, org_a, _client(session, org_a, "HP"))
    syncer = ready(hub)
    for status in (FileStatus.RECEIVED, FileStatus.RECEIVED, FileStatus.MASKED, FileStatus.MAPPED):
        file.status = status
        syncer.sync(snaps(session, org_a))
    assert (len(hub.companies), len(hub.deals), len(hub.associations)) == (1, 1, 1)
    assert hub.created == {"companies": 1, "deals": 1} and hub.updated == {
        "companies": 3,
        "deals": 3,
    }
    (deal,) = hub.deals.values()
    (company,) = hub.companies.values()
    assert hub.associations == {(deal["id"], company["id"])}


def test_a_deal_carries_the_agreed_fields_and_nothing_else(
    session: Session, org_a: Org, hub: FakeHubSpot
) -> None:
    file = blocker_file(session, org_a, code="HP")
    ready(hub).sync(snaps(session, org_a))
    deal = hub.deals[f"{org_a.tenant.slug}:HP"]["properties"]
    assert set(deal) == ALLOWED_DEAL_PROPS | {"claims_external_id"}
    assert deal["dealname"] == "HP onboarding"
    assert (deal["claims_row_count"], deal["claims_open_blockers"]) == ("200", "1")
    assert deal["claims_last_event_at"].endswith("Z") and "T" in deal["claims_last_event_at"]
    assert deal["claims_link"] == f"https://claims.example.org/ui/rules?file={file.id}"
    assert set(hub.companies["HP"]["properties"]) == {"name", "claims_client_code"}
    # what was sent: only these property names, in every request that wrote anything
    for seen in hub.seen:
        for item in (seen.body or {}).get("inputs", []) if isinstance(seen.body, dict) else []:
            sent = set(item.get("properties", {}))
            assert sent <= ALLOWED_DEAL_PROPS | {"name"}, sent


# ---------------------------------------------------------------- Live is final


def test_once_live_a_later_file_updates_only_the_counts(
    session: Session, org_a: Org, hub: FakeHubSpot
) -> None:
    client_id = _client(session, org_a, "HP")
    first = _file(session, org_a, client_id)
    first.status = FileStatus.LIVE
    syncer = ready(hub)
    syncer.sync(snaps(session, org_a))
    key = f"{org_a.tenant.slug}:HP"
    assert hub.deal_stage(key) == "Live"
    later = _file(session, org_a, client_id, sha256=_sha("feed-2"))  # a recurring feed, received
    later.row_count = 50
    session.flush()
    result = syncer.sync(snaps(session, org_a))
    assert hub.deal_stage(key) == "Live" and result.kept_final == 0  # the database says Live
    props = hub.deals[key]["properties"]
    assert props["claims_row_count"] == "50" and props["claims_open_blockers"] == "0"
    assert props["claims_link"].endswith(f"/ui/intake?file={later.id}")


def test_before_go_live_a_corrected_file_moves_the_deal_back(
    session: Session, org_a: Org, hub: FakeHubSpot
) -> None:
    client_id = _client(session, org_a, "HP")
    first = _file(session, org_a, client_id)
    first.status = FileStatus.ISSUES_SENT
    syncer = ready(hub)
    syncer.sync(snaps(session, org_a))
    key = f"{org_a.tenant.slug}:HP"
    assert hub.deal_stage(key) == "Issues sent"
    _file(session, org_a, client_id, sha256=_sha("fixed"), previous_file_id=first.id)
    syncer.sync(snaps(session, org_a))
    assert hub.deal_stage(key) == "Received"  # the corrected file started again


def test_a_deal_already_live_in_hubspot_is_never_moved_back(
    session: Session, org_a: Org, hub: FakeHubSpot
) -> None:
    """Even if our database says otherwise (a restored backup, a reset demo): HubSpot is asked
    first, and a deal at the final stage keeps it."""
    _file(session, org_a, _client(session, org_a, "HP"))  # received
    syncer = ready(hub)
    syncer.sync(snaps(session, org_a))
    key = f"{org_a.tenant.slug}:HP"
    hub.deals[key]["properties"]["dealstage"] = hub.stage_id("Live")
    result = syncer.sync(snaps(session, org_a))
    assert hub.deal_stage(key) == "Live" and result.kept_final == 1
    put = [s for s in hub.seen if s.path.endswith("/deals/batch/upsert")][-1]
    assert "dealstage" not in put.body["inputs"][0]["properties"]  # we didn't even ask


# ---------------------------------------------------------------- rate limits


def test_a_429_waits_for_retry_after_then_succeeds(
    session: Session, org_a: Org, hub: FakeHubSpot
) -> None:
    _file(session, org_a, _client(session, org_a, "HP"))
    sleeps: list[float] = []
    ready(hub)
    syncer = Syncer(client_hub(hub, sleeps), CFG)
    hub.throttle, hub.retry_after = 2, "3"
    syncer.sync(snaps(session, org_a))
    assert sleeps == [3.0, 3.0] and len(hub.deals) == 1


def test_retry_after_is_capped_and_defaults_when_missing_or_odd(
    session: Session, org_a: Org, hub: FakeHubSpot
) -> None:
    ready(hub)
    for header, expected in (("9999", 30.0), (None, 10.0), ("soon", 10.0), ("-5", 0.0)):
        sleeps: list[float] = []
        hub.throttle, hub.retry_after = 1, header
        client_hub(hub, sleeps).pipelines()
        assert sleeps == [expected], header


def test_a_persistent_429_becomes_rate_limited_and_the_outbox_retries_later(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    hub: FakeHubSpot, enabled: None,
) -> None:  # fmt: skip
    _file(session, org_a, _client(session, org_a, "HP"))
    ready(hub)
    (row,) = pending(session, org_a)[-1:]
    sleeps: list[float] = []
    hub.throttle = 1000
    counts = notifier(session_factory, ingestion, hub, sleeps).deliver()
    assert counts["retry"] >= 1 and counts["sent"] == 0
    assert set(sleeps) >= {3.0}  # waited out the 429s, then the outbox's own backoff
    session.refresh(row)
    assert (row.status, row.last_error) == ("pending", "rate_limited")
    hub.throttle = 0
    row.next_attempt_at = row.created_at
    session.flush()
    assert notifier(session_factory, ingestion, hub).deliver()["sent"] >= 1
    assert len(hub.deals) == 1


# ---------------------------------------------------------------- outbox, tokens, PII


def test_a_status_change_queues_one_sync_and_delivery_syncs_the_current_state(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    hub: FakeHubSpot, enabled: None,
) -> None:  # fmt: skip
    ready(hub)
    client_id = _client(session, org_a, "HP")
    file = _file(session, org_a, client_id)
    assert len(pending(session, org_a)) == 1  # create + register + changes coalesce into one
    assert pending(session, org_a)[0].payload["client_id"] == str(client_id)
    file.status = FileStatus.RULES_RUN  # the file moved on before the row was delivered
    session.flush()
    assert notifier(session_factory, ingestion, hub).deliver()["sent"] == 1
    assert hub.deal_stage(f"{org_a.tenant.slug}:HP") == "Mapping"  # current, not queued state
    assert [r.status for r in pending(session, org_a)] == [OutboxStatus.SENT]


def test_a_change_made_while_a_sync_is_being_delivered_queues_another(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    hub: FakeHubSpot, enabled: None,
) -> None:  # fmt: skip
    """Regression (found in the live check): a status change that lands after the sync took
    its snapshot used to be coalesced into the row being sent, and was never synced."""
    ready(hub)
    file = _file(session, org_a, _client(session, org_a, "HP"))  # queues the first sync
    moved: list[bool] = []

    def mid_delivery(seen: Any) -> None:  # noqa: ANN401
        if seen.path.endswith("/deals/batch/upsert") and not moved:
            moved.append(True)  # the file moves on while HubSpot is still being written to
            service._set_status(session, org_a.scope, org_a.analyst, file, FileStatus.ISSUES_SENT)

    hub.hook = mid_delivery
    n = notifier(session_factory, ingestion, hub)
    n.deliver()
    assert moved and sorted(r.status for r in pending(session, org_a)) == ["pending", "sent"]
    key = f"{org_a.tenant.slug}:HP"
    assert hub.deal_stage(key) == "Received"  # what the first sync saw
    hub.hook = None
    n.deliver()  # the second sync, queued by the change
    assert hub.deal_stage(key) == "Issues sent"
    assert {r.status for r in pending(session, org_a)} == {"sent"}


def test_the_token_never_reaches_a_log_the_audit_log_or_a_row(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    hub: FakeHubSpot, enabled: None, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    caplog.set_level(logging.DEBUG)
    ready(hub)
    _file(session, org_a, _client(session, org_a, "HP"))
    n = notifier(session_factory, ingestion, hub)
    n.deliver()
    hub.fail["/crm/v3/objects"] = 500  # an error path too
    emit_sync(session, org_a.scope, _client(session, org_a, "HP2"))  # (queued: no sync waiting)
    n.deliver()
    token = hub.token
    trail = caplog.text + "".join(f"{a.details}" for a in session.scalars(select(AuditLog)))
    trail += "".join(f"{r.payload} {r.last_error}" for r in pending(session))
    trail += repr(NotifyConfig.from_env()) + repr(client_hub(hub))
    assert token not in trail and "Bearer" not in trail
    assert {s.authorization for s in hub.seen} == {f"Bearer {token}"}  # only in the header
    with pytest.raises(HubSpotError) as info:
        HubSpotClient("wrong-token-xyz", hub).pipelines()
    assert info.value.code == "unauthorized" and "wrong-token-xyz" not in str(info.value)


def test_nothing_about_a_files_contents_is_sent(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    hub: FakeHubSpot, enabled: None,
) -> None:  # fmt: skip
    root, entry = next(p for p in week1_entries() if p[1]["client"] == 1)
    ready(hub)
    file = at_rules_run(session, org_a, ingestion, root, entry, code="NWH")
    letters.draft(session, org_a.scope, org_a.analyst, file.id)
    letters.approve(session, org_a.scope, org_a.manager, file.id)
    notifier(session_factory, ingestion, hub).deliver()
    assert hub.deal_stage(f"{org_a.tenant.slug}:NWH") == "Issues sent"
    sent = hub.bodies()
    for value in original_pii_values(root, entry):
        assert value not in sent, value
    for word in ("required", "exactly 10 digits", "claim_id", "member_id", "Clm_Nbr", "Subscriber"):
        assert word not in sent, word
    deal = hub.deals[f"{org_a.tenant.slug}:NWH"]["properties"]
    assert int(deal["claims_open_blockers"]) > 0 and int(deal["claims_row_count"]) == entry["rows"]


# ---------------------------------------------------------------- default-deny and tenants


def test_with_hubspot_tenant_unset_nothing_is_queued_or_sent(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    hub: FakeHubSpot, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setenv("HUBSPOT_TOKEN", hub.token)
    monkeypatch.delenv("HUBSPOT_TENANT", raising=False)
    file = _file(session, org_a, _client(session, org_a, "HP"))
    file.status = FileStatus.LIVE
    session.flush()
    assert pending(session) == []  # no rows at all
    # even a row that already exists (written when the setting was different) isn't delivered
    row = OutboxEvent(
        id=uuid.uuid4(),
        tenant_id=org_a.tenant.id,
        event_id=uuid.uuid4(),
        event_type="crm.sync",
        destination=Destination.HUBSPOT,
        attempts=0,
        status=OutboxStatus.PENDING,
        payload={"client_id": str(file.client_id)},
    )
    session.add(row)
    session.flush()
    counts = notifier(session_factory, ingestion, hub).deliver()
    assert counts == {"sent": 0, "retry": 0, "dead": 1} and hub.seen == []
    session.refresh(row)
    assert (row.status, row.last_error) == ("dead", "not_configured")


def _field_values(node: Any, name: str) -> list[str]:  # noqa: ANN401 - a decoded JSON body
    """Every value of a field called ``name`` anywhere in a JSON body."""
    if isinstance(node, dict):
        found = [str(v) for k, v in node.items() if k == name]
        return found + [x for v in node.values() for x in _field_values(v, name)]
    if isinstance(node, list):
        return [x for v in node for x in _field_values(v, name)]
    return []


def test_only_the_named_tenant_syncs_and_same_codes_never_mix(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, org_b: Org,
    ingestion: Ingestion, hub: FakeHubSpot, enabled: None,
) -> None:  # fmt: skip
    ready(hub)
    a_file = _file(session, org_a, _client(session, org_a, "SAME"))
    a_file.row_count = 111
    b_file = _file(session, org_b, _client(session, org_b, "SAME"), sha256=_sha("b"))
    b_file.row_count = 222
    session.flush()
    assert len(pending(session, org_a)) == 1 and pending(session, org_b) == []  # B queues nothing
    notifier(session_factory, ingestion, hub).deliver()
    assert list(hub.deals) == [f"{org_a.tenant.slug}:SAME"]
    assert hub.deals[f"{org_a.tenant.slug}:SAME"]["properties"]["claims_row_count"] == "111"
    # B's data was never even read into a request. Compare the field's values, not a substring:
    # request bodies hold generated ids (a tenant slug is random hex), and "222" can occur in one.
    counts = [
        v for s in hub.seen if s.body is not None for v in _field_values(s.body, "claims_row_count")
    ]
    assert counts and "222" not in counts and set(counts) == {"111"}
    assert snaps(session, org_b, "SAME")[0].row_count == 222  # (it exists; it just isn't synced)
    other = snaps(session, org_a, "SAME")
    assert [s.external_id for s in other] == [f"{org_a.tenant.slug}:SAME"]  # scoped to A


# ---------------------------------------------------------------- reconcile


def _reconcile_env(session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch,
                   session: Session) -> None:  # fmt: skip
    class _Engine:
        def dispose(self) -> None:
            pass

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://x@127.0.0.1/none")
    monkeypatch.setattr(crm_cli, "get_engine", lambda _url: _Engine())
    monkeypatch.setattr(crm_cli, "make_session_factory", lambda _e: session_factory)


def test_reconcile_fixes_a_drifted_stage_a_deleted_deal_and_stale_counts(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, hub: FakeHubSpot,
    enabled: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    _reconcile_env(session_factory, monkeypatch, session)
    ready_file = _file(session, org_a, _client(session, org_a, "AAA"))
    ready_file.status = FileStatus.READY_FOR_SIGNOFF
    issue_file = _file(session, org_a, _client(session, org_a, "BBB"), sha256=_sha("b"))
    issue_file.status = FileStatus.ISSUES_SENT
    session.flush()
    ready(hub)
    assert crm_cli.main(["reconcile"], requester=hub) == 0
    out = capsys.readouterr().out
    assert "clients=2 companies=2 deals=2" in out
    slug = org_a.tenant.slug
    # someone edits a deal by hand, a deal is deleted, a count goes stale
    hub.deals[f"{slug}:AAA"]["properties"]["dealstage"] = hub.stage_id("Received")
    del hub.deals[f"{slug}:BBB"]
    hub.deals[f"{slug}:AAA"]["properties"]["claims_row_count"] = "999999"
    assert crm_cli.main(["reconcile"], requester=hub) == 0
    assert hub.deal_stage(f"{slug}:AAA") == "Ready for sign-off"
    assert hub.deal_stage(f"{slug}:BBB") == "Issues sent"  # re-created
    assert hub.deals[f"{slug}:AAA"]["properties"]["claims_row_count"] == "200"
    assert (len(hub.companies), len(hub.deals)) == (2, 2)
    # one client only, and an unknown one
    hub.deals[f"{slug}:AAA"]["properties"]["dealstage"] = hub.stage_id("Received")
    hub.deals[f"{slug}:BBB"]["properties"]["dealstage"] = hub.stage_id("Received")
    assert crm_cli.main(["reconcile", "--client", "AAA"], requester=hub) == 0
    assert hub.deal_stage(f"{slug}:AAA") == "Ready for sign-off"
    assert hub.deal_stage(f"{slug}:BBB") == "Received"  # untouched
    assert crm_cli.main(["reconcile", "--client", "NOPE"], requester=hub) == 2


def test_reconcile_and_setup_refuse_to_run_without_a_named_tenant(
    session_factory: sessionmaker[Session], session: Session, hub: FakeHubSpot,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    _reconcile_env(session_factory, monkeypatch, session)
    monkeypatch.setenv("HUBSPOT_TOKEN", hub.token)
    monkeypatch.delenv("HUBSPOT_TENANT", raising=False)
    assert crm_cli.main(["reconcile"], requester=hub) == 2
    assert crm_cli.main(["setup"], requester=hub) == 2
    assert "nothing syncs unless a tenant is named" in capsys.readouterr().err
    assert hub.seen == []
    monkeypatch.setenv("HUBSPOT_TENANT", "no-such-tenant")
    assert crm_cli.main(["reconcile"], requester=hub) == 2
    assert crm_cli.main(["bogus"], requester=hub) == 2 and crm_cli.main([], requester=hub) == 2


def test_reconcile_without_setup_says_so(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, hub: FakeHubSpot,
    enabled: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    _reconcile_env(session_factory, monkeypatch, session)
    _file(session, org_a, _client(session, org_a, "HP"))
    session.flush()
    hub.properties["companies"]["claims_client_code"] = {}
    assert crm_cli.main(["reconcile"], requester=hub) == 1
    assert "setup_needed" in capsys.readouterr().err


# ---------------------------------------------------------------- setup


def test_setup_creates_the_pipeline_and_properties_once(hub: FakeHubSpot) -> None:
    first = crm_setup.run(client_hub(hub), CFG)
    assert first["pipeline_created"] and not first["pipeline_renamed"]
    assert len(first["properties_created"]) == 6
    (target,) = [p for p in hub.pipelines if p["label"] == "Implementation"]
    assert [s["label"] for s in target["stages"]] == CFG.stage_labels
    assert hub.properties["deals"]["claims_external_id"]["hasUniqueValue"] is True
    assert hub.properties["companies"]["claims_client_code"]["hasUniqueValue"] is True
    again = crm_setup.run(client_hub(hub), CFG)
    assert again["properties_created"] == [] and again["stages_created"] == []
    assert not again["pipeline_created"] and len(hub.pipelines) == 2


def test_on_a_one_pipeline_plan_the_default_pipeline_is_renamed(hub: FakeHubSpot) -> None:
    hub.max_pipelines = 1
    report = crm_setup.run(client_hub(hub), CFG)
    assert report["pipeline_renamed"] and not report["pipeline_created"]
    (pipeline,) = hub.pipelines
    assert pipeline["label"] == "Implementation"
    assert set(CFG.stage_labels) <= {s["label"] for s in pipeline["stages"]}
    assert report["unused_stages"] == ["Appointment Scheduled", "Qualified To Buy"]  # kept
    pruned = crm_setup.run(client_hub(hub), CFG, prune_default_stages=True)
    assert pruned["stages_removed"] == ["Appointment Scheduled", "Qualified To Buy"]
    labels = {s["label"] for s in pipeline["stages"]}
    assert labels == set(CFG.stage_labels) | {"Closed Won", "Closed Lost"}  # closed ones stay
    assert crm_setup.run(client_hub(hub), CFG)["stages_created"] == []


def test_pruning_leaves_a_stage_that_has_deals(hub: FakeHubSpot) -> None:
    hub.max_pipelines = 1
    crm_setup.run(client_hub(hub), CFG)
    hub.deals["x"] = {"id": "1", "properties": {"dealstage": "appointmentscheduled"}}
    pruned = crm_setup.run(client_hub(hub), CFG, prune_default_stages=True)
    assert pruned["stages_removed"] == ["Qualified To Buy"]
    assert pruned["unused_stages"] == ["Appointment Scheduled"]


def test_syncing_before_setup_is_a_final_setup_needed_error(
    session: Session, org_a: Org, hub: FakeHubSpot
) -> None:
    _file(session, org_a, _client(session, org_a, "HP"))
    hub.properties["companies"]["claims_client_code"] = {}
    with pytest.raises(HubSpotError) as info:
        Syncer(client_hub(hub), CFG).sync(snaps(session, org_a))
    assert info.value.code == "setup_needed"


# ---------------------------------------------------------------- delivery outcomes


@pytest.mark.parametrize(("status", "outcome", "error"), [
    (401, "dead", "unauthorized"), (403, "dead", "forbidden"), (400, "dead", "invalid_request"),
    (500, "retry", "server_error"), (502, "retry", "server_error"),
])  # fmt: skip
def test_which_hubspot_failures_are_final(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    hub: FakeHubSpot, enabled: None, status: int, outcome: str, error: str,
) -> None:  # fmt: skip
    ready(hub)
    _file(session, org_a, _client(session, org_a, "HP"))
    hub.fail["/crm/v3/objects/companies"] = status
    counts = notifier(session_factory, ingestion, hub).deliver()
    assert counts[outcome] == 1
    assert pending(session, org_a)[0].last_error == error


def test_pending_syncs_are_resent_when_the_app_starts(
    session: Session, session_factory: sessionmaker[Session], org_a: Org, ingestion: Ingestion,
    hub: FakeHubSpot, enabled: None, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    ready(hub)
    file = _file(session, org_a, _client(session, org_a, "HP"))
    file.status = FileStatus.ISSUES_SENT
    session.commit()
    assert [r.status for r in pending(session, org_a)] == ["pending"]  # the app was down
    started = Notifier(session_factory, file_keys=ingestion.file_keys, crm_requester=hub,
                       spawn=lambda fn: fn(), sleep=lambda _s: None)  # fmt: skip
    with TestClient(create_app(session_factory, ingestion=ingestion, notifier=started)):
        pass
    assert hub.deal_stage(f"{org_a.tenant.slug}:HP") == "Issues sent"


def test_blockers_count_only_the_latest_files_failing_blockers(
    session: Session, org_a: Org
) -> None:
    file: ClaimsFile = blocker_file(session, org_a, code="HP")
    (snap,) = snaps(session, org_a)
    assert snap.open_blockers == 1 and snap.stage == "Mapping"
    assert snap.link == f"https://claims.example.org/ui/rules?file={file.id}"
