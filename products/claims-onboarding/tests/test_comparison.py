"""Resubmission comparison (Phase 7a; ADR 0017): fixed / still open / new / regressed by rule,
and row and column changes. Client 1's corrected resubmission is checked against its answer
key."""

from __future__ import annotations

import json
import uuid
from collections import Counter

import pytest
from ai_platform_auth import NotFound
from claims_onboarding import service
from claims_onboarding.demo_story import corrected_file
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.letters import compare
from claims_onboarding.letters import service as letters
from claims_onboarding.models import ClaimsFile, FileStatus, RuleDefinition, RuleKind, Severity
from claims_onboarding.rules import service as rules
from sqlalchemy import select
from sqlalchemy.orm import Session

from .conftest import Org
from .letter_helpers import (
    PROFILES,
    at_rules_run,
    ingest_mapped,
    original_pii_values,
    week1_entries,
)
from .test_service import _client, _file, _sha, _to_rules_run

CLIENT1 = next(pair for pair in week1_entries() if pair[1]["client"] == 1)


def send_letter(session: Session, org: Org, file: ClaimsFile) -> None:
    letters.draft(session, org.scope, org.analyst, file.id)
    letters.approve(session, org.scope, org.manager, file.id)


def test_clients_corrected_resubmission_against_the_answer_key(
    session: Session, org_a: Org, ingestion: Ingestion
) -> None:
    root, entry = CLIENT1
    first = at_rules_run(session, org_a, ingestion, root, entry, code="NWH")
    assert compare.get(session, org_a.scope, first.id) is None  # a first file has no comparison
    send_letter(session, org_a, first)

    errors = json.loads((root / entry["error_key"]["path"]).read_text("utf-8"))["errors"]
    bad_rows = {e["row"] for e in errors}
    expected = Counter(f"{e['field']}: {e['rule']}" for e in errors)

    name, data = corrected_file(PROFILES[1], entry)
    second = ingest_mapped(session, org_a, ingestion, root, entry, code="NWH", filename=name,
                           data=data, previous=first)  # fmt: skip
    assert second.previous_file_id == first.id
    rules.run_rules(session, org_a.scope, org_a.analyst, second.id, ingestion.file_keys)

    result = compare.get(session, org_a.scope, second.id)
    assert result is not None
    # every rule that failed on the original is fixed; nothing is still open, new or regressed
    assert {f["rule"] for f in result["fixed"]} == set(expected)
    assert result["still_open"] == [] and result["new"] == [] and result["regressed"] == []
    assert result["summary"] == {"fixed": len(expected), "still_open": 0, "new": 0, "regressed": 0}
    # the rows each rule had failed on are as the answer key says (distinct failing rows)
    by_rule: dict[str, set[int]] = {}
    for e in errors:
        by_rule.setdefault(f"{e['field']}: {e['rule']}", set()).add(e["row"])
    assert {f["rule"]: f["previous_rows"] for f in result["fixed"]} == {
        k: len(v) for k, v in by_rule.items()}  # fmt: skip
    # rows: the planted-error rows are gone; columns: the same headings, same mapping
    assert result["rows"] == {"previous": entry["rows"], "now": entry["rows"] - len(bad_rows),
                              "change": -len(bad_rows)}  # fmt: skip
    assert result["columns"] == {"added": [], "removed": [], "remapped": []}
    assert (result["sequence"], result["previous_sequence"]) == (2, 1)
    # no values anywhere in it: counts and headings only
    blob = json.dumps(result)
    assert all(value not in blob for value in original_pii_values(root, entry))
    # and it is stored with the file, replaced if the rules run again
    again = rules.run_rules(session, org_a.scope, org_a.analyst, second.id, ingestion.file_keys)
    assert again["failing_blockers"] == 0 and compare.get(session, org_a.scope, second.id) == result


def _blocker(session: Session, org: Org, key: str, field: str, text: str,
             file: ClaimsFile, rows: int) -> None:  # fmt: skip
    existing = list(
        session.scalars(
            select(RuleDefinition).where(
                RuleDefinition.tenant_id == org.tenant.id, RuleDefinition.rule_key == key
            )
        )
    )
    rule = existing[0] if existing else service.add_rule_definition(
        session, org.scope, org.analyst, rule_key=key, target_field=field, rule_text=text,
        severity=Severity.BLOCKER, kind=RuleKind.BUILT_IN)  # fmt: skip
    service.record_rule_result(session, org.scope, org.analyst, file.id,
                               rule_definition_id=rule.id, failed_rows=rows)  # fmt: skip


def test_fixed_still_open_new_and_regressed_across_three_files(
    session: Session, org_a: Org
) -> None:
    client_id = _client(session, org_a)
    a = _file(session, org_a, client_id, sha256=_sha("a"))
    _to_rules_run(session, org_a, a, approver=org_a.analyst)
    _blocker(session, org_a, "x", "claim_id", "required", a, 10)
    _blocker(session, org_a, "y", "member_id", "unique", a, 4)
    send_letter(session, org_a, a)

    b = _file(session, org_a, client_id, sha256=_sha("b"), previous_file_id=a.id)
    _to_rules_run(session, org_a, b, approver=org_a.analyst)
    _blocker(session, org_a, "x", "claim_id", "required", b, 3)  # fewer, but still open
    _blocker(session, org_a, "z", "service_date", "not in the future", b, 2)  # new
    result_b = compare.compute(session, org_a.scope, b.id)
    assert result_b is not None
    assert [(i["key"], i["previous_rows"]) for i in result_b["fixed"]] == [("y", 4)]
    assert [(i["key"], i["previous_rows"], i["rows"], i["change"]) for i in result_b["still_open"]
            ] == [("x", 10, 3, -7)]  # fmt: skip
    assert [(i["key"], i["rows"]) for i in result_b["new"]] == [("z", 2)]
    assert result_b["regressed"] == []
    assert result_b["rows"]["change"] == 0
    send_letter(session, org_a, b)

    c = _file(session, org_a, client_id, sha256=_sha("c"), previous_file_id=b.id)
    _to_rules_run(session, org_a, c, approver=org_a.analyst)
    _blocker(session, org_a, "y", "member_id", "unique", c, 1)  # failed in a, passed in b
    result_c = compare.compute(session, org_a.scope, c.id)
    assert result_c is not None
    assert [i["key"] for i in result_c["regressed"]] == ["y"]
    assert sorted(i["key"] for i in result_c["fixed"]) == ["x", "z"] and result_c["new"] == []


def test_changed_columns_are_reported(session: Session, org_a: Org) -> None:
    client_id = _client(session, org_a)
    a = _file(session, org_a, client_id, sha256=_sha("a"))
    _to_rules_run(session, org_a, a, approver=org_a.analyst)
    _blocker(session, org_a, "x", "claim_id", "required", a, 2)
    send_letter(session, org_a, a)
    b = _file(session, org_a, client_id, sha256=_sha("b"), previous_file_id=a.id,
              headers=["CLM_NBR", "MBR_ID", "SVC_DT", "NEW_COL"])  # fmt: skip
    b.status = FileStatus.RULES_RUN  # (state shortcut: only the comparison is under test)
    result = compare.compute(session, org_a.scope, b.id)
    assert result is not None
    assert result["columns"]["added"] == ["NEW_COL"]
    assert result["columns"]["removed"] == ["BILLED_AMT"] and result["columns"]["remapped"] == []


def test_the_comparison_endpoint_is_404_for_a_first_file(session: Session, org_a: Org) -> None:
    file = _file(session, org_a, _client(session, org_a))
    assert compare.get(session, org_a.scope, file.id) is None
    with pytest.raises(NotFound):
        compare.get(session, org_a.scope, uuid.uuid4())
