"""Recurring feeds end to end (Phase 8; ADR 0020): onboarding fixes mapping v1, a recurring file
carries it with no model call, schema and data changes become exceptions with reasons, a clean
file is auto-accepted only when every check passes, and a manager accepts exceptions under
four-eyes. Real service calls on synthetic files (BWB: about 300 rows, the quickest client)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from ai_platform_auth import Conflict, PermissionDenied
from ai_platform_auth.models import AuditLog
from ai_platform_gateway import set_gateway
from claims_onboarding import service
from claims_onboarding.app import create_app
from claims_onboarding.crm import config as crm_config
from claims_onboarding.crm import snapshot
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.mapping.embed import set_embedder
from claims_onboarding.models import (
    ClaimsFile,
    Client,
    ColumnMapping,
    FileStatus,
    MappingStatus,
    OutboxEvent,
    RecurringCheck,
    RecurringOutcome,
)
from claims_onboarding.models import (
    ClientMappingVersion as Version,
)
from claims_onboarding.notify import events
from claims_onboarding.notify.delivery import slack_message
from claims_onboarding.recurring import __main__ as recurring_cli
from claims_onboarding.recurring import evalworld as ew
from claims_onboarding.recurring import service as rs
from claims_onboarding.recurring.evaluate import headers_sent
from claims_onboarding.rules import service as rules
from claims_onboarding.status import InvalidTransition
from claims_onboarding.synthetic.formats import read, write
from claims_onboarding.synthetic.generate import Planted, build_file
from claims_onboarding.synthetic.profiles import CLIENTS
from claims_onboarding.synthetic.recurring import RECURRING_DIR, SCENARIOS
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, PASSWORD, Org
from .mapping_fakes import FakeEmbedder
from .notify_helpers import SLACK_URL

PROFILE = next(c for c in CLIENTS if c.code == "BWB")
HHP = next(c for c in CLIENTS if c.code == "HHP")
SCENARIO = {s.id: s for s in SCENARIOS}
Table = tuple[list[str], list[list[str]]]


@pytest.fixture
def world(session: Session, org_a: Org, ingestion: Ingestion,
          monkeypatch: pytest.MonkeyPatch) -> Iterator[ew.World]:  # fmt: skip
    set_embedder(FakeEmbedder())
    monkeypatch.setenv("RECURRING_AUTO_ACCEPT_TENANTS", org_a.tenant.slug)
    w = ew.World(session, org_a.scope, ingestion, org_a.analyst, org_a.manager)
    yield w
    w.close()
    set_embedder(None)
    set_gateway(None)


@pytest.fixture
def feed(world: ew.World) -> Client:
    """BWB onboarded (week 1 corrected, live: mapping v1) and week 2 accepted (v2)."""
    client, _ = world.onboard(PROFILE)
    world.week2(PROFILE, client, corrected=True)
    return client


def frozen(scenario_id: str) -> tuple[str, bytes]:
    s = SCENARIO[scenario_id]
    path = RECURRING_DIR / s.client.slug / f"week{s.week}{s.client.fmt.extension}"
    return path.name, path.read_bytes()


def variant(transform: Callable[[list[str], list[list[str]]], Table],
            base: str = "bwb-w4-clean") -> tuple[str, bytes]:  # fmt: skip
    """The frozen clean file with its headings or rows changed."""
    name, data = frozen(base)
    headers, rows = read(PROFILE.fmt, data)
    headers, rows = transform(headers, rows)
    return f"variant-{name}", write(PROFILE.fmt, headers, rows, None)


def check_of(world: ew.World, file: ClaimsFile) -> RecurringCheck:
    check = rs.get_check(world.s, world.scope, file.id)
    assert check is not None
    return check


def audit_rows(session: Session, org: Org, action: str) -> list[AuditLog]:
    return list(session.scalars(select(AuditLog).where(AuditLog.tenant_id == org.tenant.id,
                                                       AuditLog.action == action)))  # fmt: skip


def kinds(check: RecurringCheck) -> set[str]:
    return {str(r["kind"]) for r in check.reasons}


def targets_for(world: ew.World, client: Client, renamed: dict[str, str] | None = None
                ) -> dict[str, str]:  # fmt: skip
    """header -> target field from the version in force, with some headings renamed."""
    version = rs.latest_version(world.s, world.scope, client.id)
    assert version is not None
    out = {c["header"]: c["target_field"] or "unmapped" for c in version.columns}
    for old, new in (renamed or {}).items():
        out[new] = out.pop(old)
    return out


def rename_npi(h: list[str], rows: list[list[str]]) -> Table:
    return ["Rendering NPI" if x == "Npi" else x for x in h], rows


# ---------------------------------------------------------------- versions


def test_the_first_file_to_go_live_fixes_mapping_v1_and_week_two_makes_v2(
    world: ew.World, feed: Client, org_a: Org
) -> None:
    versions = list(world.s.scalars(world.scope.apply(select(Version), Version)
                                    .order_by(Version.version)))  # fmt: skip
    assert [(v.version, v.kind) for v in versions] == [(1, "onboarding"), (2, "recurring")]
    headings = [c["header"] for c in versions[1].columns]
    assert "Charge_Total" in headings and "Line_Seq" in headings  # week 2's rename and new column
    mapped = {c["target_field"] for c in versions[1].columns if c["target_field"]}
    assert {"claim_id", "service_date", "billed_amount"} <= mapped and len(mapped) == 13
    assert all(c["shapes"] for c in versions[1].columns if c["target_field"])  # structure only
    assert len(audit_rows(world.s, org_a, "claims.mapping.version_created")) == 2


def test_a_file_of_a_client_with_no_version_is_not_recurring(world: ew.World) -> None:
    client = world.client(PROFILE)
    file = world.ingest(client, *frozen("bwb-w4-clean"))
    assert rs.get_check(world.s, world.scope, file.id) is None
    assert file.status == FileStatus.RECEIVED  # the normal path starts here


# ---------------------------------------------------------------- carried mappings: no model


def test_carried_mappings_never_call_a_model_and_say_where_they_came_from(
    world: ew.World, feed: Client, org_a: Org
) -> None:
    before = len(world.gateway.prompts)
    file = world.ingest(feed, *frozen("bwb-w4-clean"))
    assert world.gateway.prompts[before:] == []  # not even an attempted call
    mappings = list(world.s.scalars(world.scope.apply(select(ColumnMapping), ColumnMapping)
                                    .where(ColumnMapping.file_id == file.id)))  # fmt: skip
    system = rs.system_user(world.s, org_a.tenant.id)
    assert len(mappings) == 13 and all(m.status == MappingStatus.APPROVED for m in mappings)
    assert {m.model for m in mappings} == {None} and {m.approved_by for m in mappings} == {
        system.id
    }
    assert all(m.sources and m.sources["carried_from_version"] == 2 for m in mappings)
    assert {m.reason for m in mappings} == {"Carried from mapping v2"}
    (row,) = [a for a in audit_rows(world.s, org_a, "claims.mapping.carried")
              if a.resource_id == str(file.id)]  # fmt: skip
    assert row.details["carried"] == 13 and row.details["model_calls"] == 0
    assert row.details["version"] == 2 and "claim_id" in row.details["fields"]
    assert system.is_active is False and system.password_hash == "!"  # it can never sign in


def test_only_the_changed_columns_are_sent_to_phase_five(world: ew.World, feed: Client) -> None:
    before = len(world.gateway.prompts)
    file = world.ingest(feed, *frozen("bwb-w3-added"))
    sent = world.gateway.prompts[before:]
    assert len(sent) == 1 and headers_sent(sent) == ["Network Tier"]  # nothing carried is sent
    assert file.status == FileStatus.MAPPED  # suggestions were made for the new column
    check = check_of(world, file)
    assert (check.carried, check.changed, check.columns) == (13, 1, 17)
    carried = world.s.scalar(select(func.count()).select_from(ColumnMapping).where(
        ColumnMapping.file_id == file.id, ColumnMapping.model.is_(None)))  # fmt: skip
    assert carried == 13


# ---------------------------------------------------------------- each kind of schema change


def test_a_renamed_column_is_an_exception_with_the_pair_and_a_next_step(
    world: ew.World, feed: Client
) -> None:
    file = world.ingest(feed, *variant(rename_npi))
    check = check_of(world, file)
    assert check.outcome == RecurringOutcome.EXCEPTION and check.changed == 1
    (reason,) = check.reasons
    assert (reason["kind"], reason["field"], reason["header"]) == (
        "schema_renamed", "provider_npi", "Rendering NPI")  # fmt: skip
    col = next(c for c in check.schema_diff["columns"] if c["kind"] == "renamed")
    assert (col["old_header"], col["header"]) == ("Npi", "Rendering NPI")
    assert "Check the suggested mapping" in rs.with_steps(check.reasons)[0]["next_step"]
    assert headers_sent(world.gateway.prompts[-1:]) == ["Rendering NPI"]


def test_a_removed_column_is_a_reason(world: ew.World, feed: Client) -> None:
    def drop_zip(h: list[str], rows: list[list[str]]) -> Table:
        i = h.index("Member_Zip")
        return [x for j, x in enumerate(h) if j != i], [[v for j, v in enumerate(r) if j != i]
                                                         for r in rows]  # fmt: skip

    file = world.ingest(feed, *variant(drop_zip))
    check = check_of(world, file)
    assert "schema_removed" in kinds(check) and check.outcome == RecurringOutcome.EXCEPTION
    assert check.schema_diff["counts"]["removed"] == 1 and check.carried == 13  # all still carried


def test_a_changed_date_format_is_carried_but_never_auto_accepted(
    world: ew.World, feed: Client
) -> None:
    def dashes(h: list[str], rows: list[list[str]]) -> Table:
        cols = [h.index(x) for x in ("birth_DATE", "Service_Dt", "PAID_dt")]
        return h, [[v.replace("/", "-") if j in cols else v for j, v in enumerate(r)] for r in rows]

    file = world.ingest(feed, *variant(dashes))
    check = check_of(world, file)
    formats = [c for c in check.schema_diff["columns"] if c["kind"] == "format_changed"]
    assert len(formats) == 3 and check.carried == 13  # carried: the headings are unchanged
    assert "format_changed" in kinds(check) and file.status != FileStatus.ACCEPTED
    assert {c["target_field"] for c in formats} == {"member_dob", "service_date", "paid_date"}


def test_the_planted_date_format_file_prompts_for_the_clients_parse_settings(
    world: ew.World, session: Session
) -> None:
    client, _ = world.onboard(HHP)
    world.week2(HHP, client, corrected=True)
    file = world.ingest(client, *frozen("hhp-w4-date"))
    check = check_of(world, file)
    assert kinds(check) >= {"format_changed", "blockers"}
    fc = next(c for c in check.schema_diff["columns"] if c["kind"] == "format_changed")
    assert fc["target_field"] == "service_date" and fc["old_shapes"] != fc["new_shapes"]
    assert file.status == FileStatus.RULES_RUN and check.carried >= 12
    (item,) = rs.exceptions(session, world.scope)
    assert item["parse_settings"] == {"date_format": client.date_format,
                                      "amount_style": client.amount_style}  # fmt: skip
    assert "parse settings" in " ".join(r["next_step"] for r in item["reasons"])


# ---------------------------------------------------------------- the re-onboarding threshold


def many_renames(count: int) -> Callable[[list[str], list[list[str]]], Table]:
    def apply(h: list[str], rows: list[list[str]]) -> Table:
        return [f"{x} v2" if i < count else x for i, x in enumerate(h)], rows

    return apply


def test_more_than_thirty_percent_changed_is_a_reonboarding_with_nothing_carried(
    world: ew.World, feed: Client, org_a: Org
) -> None:
    before = len(world.gateway.prompts)
    file = world.ingest(feed, *variant(many_renames(6)))  # 6 of 16 columns = 37.5%
    check = check_of(world, file)
    assert check.outcome == RecurringOutcome.REONBOARDING and check.carried == 0
    assert [r["kind"] for r in check.reasons] == ["reonboarding"]
    assert check.reasons[0]["detail"] == {"changed": 6, "columns": 16, "share": 0.375}
    assert world.gateway.prompts[before:] == []  # the analyst starts a full Phase 5 run
    assert file.status == FileStatus.MASKED
    assert world.s.scalar(select(func.count()).select_from(ColumnMapping)
                          .where(ColumnMapping.file_id == file.id)) == 0  # fmt: skip
    assert len(audit_rows(world.s, org_a, "claims.recurring.reonboarding")) == 1


def test_a_reonboarding_goes_through_signoff_and_makes_the_next_version(
    world: ew.World, feed: Client, org_a: Org
) -> None:
    file = world.ingest(feed, *variant(many_renames(6)))
    h, _ = read(PROFILE.fmt, frozen("bwb-w4-clean")[1])
    old = targets_for(world, feed)
    renamed = {x: f"{x} v2" for i, x in enumerate(h) if i < 6}
    world.review(file, targets_for(world, feed, renamed))
    assert old  # (the version in force held every heading)
    summary = rules.run_rules(world.s, world.scope, world.analyst, file.id, world.ing.file_keys)
    assert summary["failing_blockers"] == 0
    service.transition(world.s, world.scope, world.analyst, file.id, FileStatus.READY_FOR_SIGNOFF)
    service.sign_off(world.s, world.scope, org_a.manager, file.id, approve=True)
    check = check_of(world, file)
    assert file.status == FileStatus.LIVE and check.outcome == RecurringOutcome.ACCEPTED
    assert check.decided_by == org_a.manager.id
    latest = rs.latest_version(world.s, world.scope, feed.id)
    assert latest is not None and latest.version == 3 and latest.kind == "onboarding"


def test_a_few_changed_columns_are_not_a_reonboarding(world: ew.World, feed: Client) -> None:
    file = world.ingest(feed, *variant(many_renames(4)))  # 4 of 16 = 25%
    check = check_of(world, file)
    assert check.outcome == RecurringOutcome.EXCEPTION and check.changed == 4


# ---------------------------------------------------------------- data drift in the flow


def spike_file() -> tuple[str, bytes]:
    built = build_file(PROFILE, 5, Planted(rows=924))  # x3 the baseline of 308
    return "spike.csv", built.data


def test_a_row_spike_is_an_exception_with_numbers_and_no_values(
    world: ew.World, feed: Client, org_a: Org
) -> None:
    name, data = spike_file()
    file = world.ingest(feed, name, data)
    check = check_of(world, file)
    assert check.outcome == RecurringOutcome.EXCEPTION and file.status == FileStatus.RULES_RUN
    flag = next(f for f in check.drift["flags"] if f["kind"] == "drift_rows")
    assert flag["detail"]["rows"] == 924 and flag["detail"]["baseline"] == pytest.approx(308.5)
    assert 2.9 <= flag["detail"]["ratio"] <= 3.0  # the median of two baseline files is their mean
    # counts only: nothing from the file's rows is in anything the check stored
    _, rows = read(PROFILE.fmt, data)
    stored = json.dumps([check.schema_diff, check.drift, check.reasons])
    values = {v for r in rows[:50] for v in r[:4] if len(v) >= 8}
    assert values and not any(v in stored for v in values)


def test_a_field_blank_far_more_often_than_before_is_flagged(world: ew.World, feed: Client) -> None:
    def blank_places(h: list[str], rows: list[list[str]]) -> Table:
        i = h.index("Place_Of_Svc")
        return h, [[*r[:i], "" if j % 5 < 2 else r[i], *r[i + 1 :]] for j, r in enumerate(rows)]

    file = world.ingest(feed, *variant(blank_places))
    check = check_of(world, file)
    flag = next(f for f in check.drift["flags"] if f["kind"] == "drift_blank")
    assert flag["field"] == "place_of_service" and flag["detail"]["blank_share"] >= 0.3


def test_a_low_cardinality_field_with_many_new_values_is_flagged(
    world: ew.World, feed: Client
) -> None:
    def many_statuses(h: list[str], rows: list[list[str]]) -> Table:
        i = h.index("claim_status")
        return h, [[*r[:i], f"STATUS{j % 60}", *r[i + 1 :]] for j, r in enumerate(rows)]

    file = world.ingest(feed, *variant(many_statuses))
    check = check_of(world, file)
    assert any(f["kind"] == "drift_distinct" and f["field"] == "claim_status"
               for f in check.drift["flags"])  # fmt: skip


# ---------------------------------------------------------------- the auto-accept gate


def test_a_clean_file_is_auto_accepted_by_the_system_with_an_audit_row(
    world: ew.World, feed: Client, org_a: Org
) -> None:
    file = world.ingest(feed, *frozen("bwb-w4-clean"))
    check = check_of(world, file)
    system = rs.system_user(world.s, org_a.tenant.id)
    assert file.status == FileStatus.ACCEPTED and check.outcome == RecurringOutcome.AUTO_ACCEPTED
    assert (check.reasons, check.decided_by, check.changed) == ([], system.id, 0)
    (row,) = [a for a in audit_rows(world.s, org_a, "claims.recurring.auto_accepted")
              if a.resource_id == str(file.id)]  # fmt: skip
    assert row.user_id == system.id and row.details["carried"] == 13
    assert check.drift["flags"] == [] and check.drift["baseline_files"] == 2


def test_a_file_near_but_inside_the_row_limit_is_still_auto_accepted(
    world: ew.World, feed: Client
) -> None:
    file = world.ingest(feed, *frozen("bwb-w5-near-limit"))  # 554 rows against a baseline of 308
    check = check_of(world, file)
    assert check.outcome == RecurringOutcome.AUTO_ACCEPTED and file.row_count == 554


def test_blocker_failures_stop_an_otherwise_clean_file(world: ew.World, feed: Client) -> None:
    def blank_claims(h: list[str], rows: list[list[str]]) -> Table:
        return h, [["", *r[1:]] if j < 3 else r for j, r in enumerate(rows)]

    file = world.ingest(feed, *variant(blank_claims))
    check = check_of(world, file)
    assert "blockers" in kinds(check) and check.outcome == RecurringOutcome.EXCEPTION
    assert file.status == FileStatus.RULES_RUN and check.changed == 0  # schema was clean


def test_a_baseline_below_the_configured_minimum_is_never_auto_accepted(
    world: ew.World, feed: Client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "limits.yaml"
    path.write_text("baseline: {max_files: 3, min_files: 3}\n")  # two accepted files exist
    monkeypatch.setenv("RECURRING_CONFIG", str(path))
    file = world.ingest(feed, *frozen("bwb-w4-clean"))
    check = check_of(world, file)
    assert kinds(check) == {"no_baseline"} and file.status == FileStatus.RULES_RUN
    assert check.drift["no_baseline"] is True and check.drift["baseline_files"] == 2


def test_auto_accept_is_off_unless_the_tenant_is_listed(
    world: ew.World, feed: Client, monkeypatch: pytest.MonkeyPatch, org_a: Org
) -> None:
    monkeypatch.delenv("RECURRING_AUTO_ACCEPT_TENANTS")
    file = world.ingest(feed, *frozen("bwb-w4-clean"))
    check = check_of(world, file)
    assert file.status == FileStatus.RULES_RUN and check.outcome == RecurringOutcome.EXCEPTION
    assert [r["kind"] for r in check.reasons] == ["auto_accept_off"]
    rs.accept_exception(world.s, world.scope, org_a.manager, file.id)  # no note: no real reason
    assert file.status == FileStatus.ACCEPTED and check.outcome == RecurringOutcome.ACCEPTED


def test_the_plain_status_move_to_accepted_is_refused(world: ew.World, feed: Client) -> None:
    file = world.ingest(feed, *frozen("bwb-w3-added"))
    with pytest.raises(InvalidTransition):
        service.transition(world.s, world.scope, world.analyst, file.id, FileStatus.ACCEPTED)


def test_processing_twice_makes_no_second_check_or_mappings(world: ew.World, feed: Client) -> None:
    file = world.ingest(feed, *frozen("bwb-w4-clean"))
    again = rs.on_ingested(world.s, world.scope, file, world.ing)
    assert again is not None and again.id == check_of(world, file).id
    assert world.s.scalar(select(func.count()).select_from(ColumnMapping)
                          .where(ColumnMapping.file_id == file.id)) == 13  # fmt: skip


def test_the_hubspot_deal_stays_live_and_only_the_counts_update(
    world: ew.World, feed: Client
) -> None:
    file = world.ingest(feed, *frozen("bwb-w5-near-limit"))
    snap = snapshot.build(world.s, world.scope, feed, crm_config.load(), "https://claims.example")
    assert snap.stage == "Live" and snap.row_count == 554 and snap.open_blockers == 0
    assert snap.link is not None and f"/ui/exceptions?file={file.id}" in snap.link


# ---------------------------------------------------------------- accepting exceptions


def review_renamed(world: ew.World, client: Client, file: ClaimsFile) -> None:
    world.review(file, targets_for(world, client, {"Npi": "Rendering NPI"}))
    rules.run_rules(world.s, world.scope, world.analyst, file.id, world.ing.file_keys)


def test_a_manager_accepts_a_reviewed_exception_and_the_next_version_is_made(
    world: ew.World, feed: Client, org_a: Org
) -> None:
    file = world.ingest(feed, *variant(rename_npi))
    review_renamed(world, feed, file)
    assert file.status == FileStatus.RULES_RUN and kinds(check_of(world, file)) == {
        "schema_renamed"
    }
    with pytest.raises(Conflict, match="note of at least"):
        rs.accept_exception(world.s, world.scope, org_a.manager, file.id)
    check = rs.accept_exception(world.s, world.scope, org_a.manager, file.id,
                                note="Confirmed with the client: NPI column renamed.")  # fmt: skip
    assert file.status == FileStatus.ACCEPTED and check.outcome == RecurringOutcome.ACCEPTED
    assert check.decided_by == org_a.manager.id and check.note
    latest = rs.latest_version(world.s, world.scope, feed.id)
    assert latest is not None and (latest.version, latest.kind) == (3, "recurring")
    assert "Rendering NPI" in [c["header"] for c in latest.columns]
    (row,) = [a for a in audit_rows(world.s, org_a, "claims.recurring.accepted")
              if a.resource_id == str(file.id)]  # fmt: skip
    assert row.details["reasons"] == {"schema_renamed": 1} and row.details["note_length"] > 0
    assert "Confirmed with the client" not in json.dumps(row.details)  # counts, not the note


def test_no_new_version_when_the_mappings_did_not_change(
    world: ew.World, feed: Client, org_a: Org
) -> None:
    file = world.ingest(feed, *frozen("bwb-w3-added"))
    world.review(file, targets_for(world, feed) | {"Network Tier": "unmapped"})
    rules.run_rules(world.s, world.scope, world.analyst, file.id, world.ing.file_keys)
    rs.accept_exception(world.s, world.scope, org_a.manager, file.id, note="New column ignored.")
    latest = rs.latest_version(world.s, world.scope, feed.id)
    assert latest is not None and latest.version == 2  # an unmapped column changes no mapping


def test_four_eyes_the_person_who_approved_a_mapping_cannot_accept(
    world: ew.World, feed: Client, org_a: Org
) -> None:
    file = world.ingest(feed, *variant(rename_npi))
    world.analyst = org_a.manager  # this manager reviews (and approves) the changed mapping
    review_renamed(world, feed, file)
    with pytest.raises(PermissionDenied, match="four-eyes"):
        rs.accept_exception(world.s, world.scope, org_a.manager, file.id, note="Looks right to me.")
    rs.accept_exception(world.s, world.scope, org_a.manager2, file.id, note="Second pair of eyes.")
    assert file.status == FileStatus.ACCEPTED


def test_only_a_manager_can_accept(world: ew.World, feed: Client, org_a: Org) -> None:
    file = world.ingest(feed, *variant(rename_npi))
    review_renamed(world, feed, file)
    for who in (org_a.analyst, org_a.viewer):
        with pytest.raises(PermissionDenied):
            rs.accept_exception(world.s, world.scope, who, file.id, note="not allowed anyway")


def test_a_file_with_failed_blockers_goes_back_to_the_client_not_to_acceptance(
    world: ew.World, feed: Client, org_a: Org
) -> None:
    def blank_claims(h: list[str], rows: list[list[str]]) -> Table:
        return h, [["", *r[1:]] if j < 3 else r for j, r in enumerate(rows)]

    file = world.ingest(feed, *variant(blank_claims))
    with pytest.raises(Conflict, match="blocker rules failed"):
        rs.accept_exception(world.s, world.scope, org_a.manager, file.id, note="cannot do this")


def test_accepting_needs_a_recurring_exception_at_rules_run(
    world: ew.World, feed: Client, org_a: Org
) -> None:
    clean = world.ingest(feed, *frozen("bwb-w4-clean"))  # already accepted
    with pytest.raises(Conflict):
        rs.accept_exception(world.s, world.scope, org_a.manager, clean.id, note="again please")
    added = world.ingest(feed, *frozen("bwb-w3-added"))  # still at mapped
    with pytest.raises(Conflict, match="at rules_run"):
        rs.accept_exception(world.s, world.scope, org_a.manager, added.id, note="too early now")
    reon = world.ingest(feed, *variant(many_renames(6)))
    with pytest.raises(Conflict, match="re-onboarding"):
        rs.accept_exception(world.s, world.scope, org_a.manager, reon.id, note="no such shortcut")


def test_a_format_change_needs_the_parse_settings_confirmed_before_acceptance(
    world: ew.World, feed: Client, org_a: Org
) -> None:
    def dashes(h: list[str], rows: list[list[str]]) -> Table:
        cols = [h.index(x) for x in ("birth_DATE", "Service_Dt", "PAID_dt")]
        return h, [[v.replace("/", "-") if j in cols else v for j, v in enumerate(r)] for r in rows]

    file = world.ingest(feed, *variant(dashes))
    assert "blockers" in kinds(check_of(world, file))  # the client's date format no longer fits
    rules.set_formats(world.s, world.scope, world.analyst, feed.id, date_format="YYYY-MM-DD",
                      amount_style=feed.amount_style)  # fmt: skip
    rules.run_rules(world.s, world.scope, world.analyst, file.id, world.ing.file_keys)
    check = check_of(world, file)
    assert kinds(check) == {"format_changed"}  # the blockers cleared once the settings were fixed
    with pytest.raises(Conflict, match="parse settings"):
        rs.accept_exception(world.s, world.scope, org_a.manager, file.id,
                            note="Dates now use dashes.")  # fmt: skip
    rs.accept_exception(world.s, world.scope, org_a.manager, file.id, note="Dates now use dashes.",
                        parse_settings_confirmed=True)  # fmt: skip
    assert file.status == FileStatus.ACCEPTED


# ---------------------------------------------------------------- tenants, roles and the API


@pytest.fixture
def http(
    ingestion: Ingestion,
    session_factory: sessionmaker[Session],
    session: Session,
    org_a: Org,
    org_b: Org,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    session.commit()
    with TestClient(create_app(session_factory, ingestion=ingestion)) as c:
        yield c


def login(c: TestClient, org: Org, user: Any) -> dict[str, str]:  # noqa: ANN401
    r = c.post("/auth/login", data={"username": f"{org.tenant.slug}/{user.username}",
                                    "password": PASSWORD})  # fmt: skip
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_the_api_lists_exceptions_for_viewers_and_accepts_only_for_managers(
    world: ew.World, feed: Client, http: TestClient, session: Session, org_a: Org, org_b: Org
) -> None:
    file = world.ingest(feed, *variant(rename_npi))
    review_renamed(world, feed, file)
    clean = world.ingest(feed, *frozen("bwb-w4-clean"))
    session.commit()
    viewer, analyst = login(http, org_a, org_a.viewer), login(http, org_a, org_a.analyst)
    manager, other = login(http, org_a, org_a.manager), login(http, org_b, org_b.manager)
    assert http.get("/recurring/exceptions").status_code == 401
    listing = http.get("/recurring/exceptions", headers=viewer)
    assert listing.status_code == 200 and listing.json()["count"] == 1
    (item,) = listing.json()["exceptions"]
    assert item["file_id"] == str(file.id) and item["client_code"] == "BWB"
    assert [r["kind"] for r in item["reasons"]] == ["schema_renamed"]
    assert item["reasons"][0]["next_step"] and item["mapping_version"] == 2
    seen = http.get("/recurring/auto-accepted", headers=viewer).json()
    assert [f["file_id"] for f in seen["files"]] == [str(clean.id)] and seen["days"] == 7
    detail = http.get(f"/files/{file.id}/recurring", headers=viewer).json()
    assert detail["schema_diff"]["counts"]["renamed"] == 1 and "drift" in detail
    assert http.get(f"/files/{file.id}/recurring", headers=other).status_code == 404
    body = {"note": "Checked with the client.", "parse_settings_confirmed": False}
    for who in (viewer, analyst):
        assert http.post(f"/files/{file.id}/accept", json=body, headers=who).status_code == 403
    assert http.post(f"/files/{file.id}/accept", json=body, headers=other).status_code == 404
    done = http.post(f"/files/{file.id}/accept", json=body, headers=manager)
    assert done.status_code == 200 and done.json()["outcome"] == "accepted"
    assert http.get("/recurring/exceptions", headers=viewer).json()["count"] == 0
    assert http.post(f"/files/{file.id}/accept", json=body, headers=manager).status_code == 409


def test_tenants_never_share_versions_checks_or_exceptions(
    world: ew.World, feed: Client, session: Session, org_a: Org, org_b: Org, ingestion: Ingestion
) -> None:
    from claims_onboarding.ingestion import pipeline
    from claims_onboarding.ingestion.sources import IncomingFile

    world.ingest(feed, *variant(rename_npi))  # an exception in tenant A
    theirs = service.create_client(session, org_b.scope, org_b.analyst, code="BWB",
                                   name="Same code, other tenant")  # fmt: skip
    name, data = frozen("bwb-w4-clean")
    incoming = IncomingFile(name, data, "upload", org_b.analyst.id)
    result = pipeline.ingest(session, org_b.scope, org_b.analyst, theirs.id, incoming, ingestion)
    assert result.file is not None
    assert rs.latest_version(session, org_b.scope, theirs.id) is None  # A's v2 is invisible
    assert rs.get_check(session, org_b.scope, result.file.id) is None  # so not recurring for B
    assert result.file.status == FileStatus.RECEIVED
    assert (
        len(rs.exceptions(session, org_a.scope)) == 1 and rs.exceptions(session, org_b.scope) == []
    )
    assert rs.recent_auto_accepted(session, org_b.scope) == []
    assert rs.digest_counts(session, org_b.scope)["exceptions"] == 0


# ---------------------------------------------------------------- Slack and the digest


def test_the_exception_event_carries_reason_counts_and_a_link_only(
    world: ew.World, feed: Client, org_a: Org, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SLACK_WEBHOOK_URL", SLACK_URL)
    monkeypatch.setenv("APP_BASE_URL", "https://claims.example.org")
    name, data = frozen("bwb-w3-added")
    file = world.ingest(feed, name, data)
    rows = list(
        world.s.scalars(
            select(OutboxEvent).where(
                OutboxEvent.tenant_id == org_a.tenant.id, OutboxEvent.event_type == events.EXCEPTION
            )
        )
    )
    assert len(rows) == 1 and rows[0].destination == "slack"
    payload = rows[0].payload
    assert set(payload) <= events.PAYLOAD_KEYS and payload["reasons"] == {"schema_added": 1}
    assert payload["link"] == f"https://claims.example.org/ui/exceptions?file={file.id}"
    text = json.dumps(payload) + slack_message(payload)["text"]
    assert "schema_added x1" in text
    _, table = read(PROFILE.fmt, data)
    headers, _ = read(PROFILE.fmt, data)
    leaks = [*headers, *{v for r in table[:40] for v in r if len(v) >= 6}]
    assert not any(token in text for token in leaks)  # no heading, no value


def test_an_exception_is_announced_once_per_new_reason_kind(
    world: ew.World, feed: Client, org_a: Org, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SLACK_WEBHOOK_URL", SLACK_URL)
    file = world.ingest(feed, *variant(rename_npi))  # schema_renamed at intake
    review_renamed(world, feed, file)  # rules ran: the same kind, nothing new to announce
    count = world.s.scalar(
        select(func.count())
        .select_from(OutboxEvent)
        .where(OutboxEvent.event_type == events.EXCEPTION, OutboxEvent.tenant_id == org_a.tenant.id)
    )
    assert count == 1


def test_the_daily_digest_is_counts_only(
    world: ew.World, feed: Client, org_a: Org, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SLACK_WEBHOOK_URL", SLACK_URL)
    world.ingest(feed, *frozen("bwb-w4-clean"))  # auto-accepted
    world.ingest(feed, *variant(rename_npi))  # an exception
    counts = rs.digest_counts(world.s, world.scope)
    assert counts["auto_accepted"] == 1 and counts["exceptions"] == 1
    assert counts["accepted_by_manager"] == 1 and counts["by_reason"] == {"schema_renamed": 1}
    ids = events.emit_digest(world.s, world.scope, counts)
    assert len(ids) == 1
    row = world.s.get(OutboxEvent, ids[0])
    assert row is not None and row.event_type == events.DIGEST
    assert set(row.payload) <= events.PAYLOAD_KEYS and "client_code" not in row.payload
    text = slack_message(row.payload)["text"]
    assert "1 recurring files auto-accepted" in text and "schema_renamed x1" in text


def test_the_command_line_checks_its_arguments(capsys: pytest.CaptureFixture[str]) -> None:
    assert recurring_cli.main(["nonsense"]) == 2
    assert recurring_cli.main(["digest", "--hours", "many"]) == 2
    assert "usage:" in capsys.readouterr().err


def test_a_client_that_went_live_before_phase_eight_gets_its_v1_from_the_backfill(
    world: ew.World, org_a: Org
) -> None:
    client, _ = world.onboard(PROFILE)
    world.s.execute(delete(Version))  # as if it went live before versions existed
    assert rs.latest_version(world.s, world.scope, client.id) is None
    system = rs.system_user(world.s, org_a.tenant.id)
    assert rs.backfill_versions(world.s, world.scope, system) == 1
    assert rs.backfill_versions(world.s, world.scope, system) == 0  # idempotent
    latest = rs.latest_version(world.s, world.scope, client.id)
    assert latest is not None and latest.version == 1


# ---------------------------------------------------------------- the database enforces it


def test_the_database_refuses_an_accepted_check_with_no_decider(
    world: ew.World, feed: Client
) -> None:
    file = world.ingest(feed, *frozen("bwb-w3-added"))
    check = check_of(world, file)
    check.outcome = RecurringOutcome.ACCEPTED  # no decided_by, no decided_at
    with pytest.raises(IntegrityError):
        world.s.flush()
    world.s.rollback()
