"""The follow-up automation (ADR 0017): the due date is three business days out, the issue
holds only the client code, file id, counts and link, and a malformed dispatch is refused.
The workflow file itself is checked for the permissions and the injection-safe input
handling the design relies on."""

from __future__ import annotations

import importlib.util
import sys
from datetime import date
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location("followup_due", ROOT / "scripts" / "followup_due.py")
assert SPEC and SPEC.loader
followup = importlib.util.module_from_spec(SPEC)
sys.modules["followup_due"] = followup
SPEC.loader.exec_module(followup)

GOOD = {
    "client_code": "NWH",
    "file_id": "6d041b5f-01ca-497d-99c8-32eb28918039",
    "failed_blockers": "3",
    "failed_warnings": "1",
    "failed_rows": "52",
    "link": "https://claims.example.org/ui/rules?file=6d041b5f-01ca-497d-99c8-32eb28918039",
}


@pytest.mark.parametrize(("start", "due"), [
    (date(2026, 12, 1), date(2026, 12, 4)),  # Tue -> Fri
    (date(2026, 12, 2), date(2026, 12, 7)),  # Wed -> Mon (over the weekend)
    (date(2026, 12, 3), date(2026, 12, 8)),  # Thu -> Tue
    (date(2026, 12, 4), date(2026, 12, 9)),  # Fri -> Wed
    (date(2026, 12, 5), date(2026, 12, 9)),  # Sat -> Wed
    (date(2026, 12, 6), date(2026, 12, 9)),  # Sun -> Wed
    (date(2026, 12, 7), date(2026, 12, 10)),  # Mon -> Thu
    (date(2026, 12, 31), date(2027, 1, 5)),  # over the new year
])  # fmt: skip
def test_three_business_days(start: date, due: date) -> None:
    assert followup.business_days_after(start) == due
    assert followup.business_days_after(start).weekday() < 5


def test_the_issue_has_only_code_file_counts_and_link() -> None:
    issue = followup.build_issue(GOOD, date(2026, 12, 2))
    assert issue["due"] == "2026-12-07"
    text = issue["title"] + issue["body"]
    assert "NWH" in text and GOOD["file_id"] in text and GOOD["link"] in text
    assert "52" in text and "**Due: 2026-12-07**" in text
    # everything in the text comes from the six inputs or the fixed wording: no rule, heading
    # or value can appear because none is ever passed in
    leftover = text
    for value in GOOD.values():
        leftover = leftover.replace(value, "")
    assert "required" not in leftover and "claim_id" not in leftover


@pytest.mark.parametrize("change", [
    {"client_code": "NWH; rm -rf /"}, {"client_code": "x" * 41}, {"client_code": ""},
    {"file_id": "not-a-uuid"}, {"failed_rows": "52 rows"}, {"failed_blockers": "-1"},
    {"link": "javascript:alert(1)"}, {"link": "https://x.example/other?file=1"},
    {"link": "https://claims.example.org/ui/rules?file=6d041b5f-01ca-497d-99c8-32eb28918039\n"},
])  # fmt: skip
def test_a_malformed_dispatch_is_refused(change: dict[str, str]) -> None:
    with pytest.raises(followup.BadInput):
        followup.build_issue({**GOOD, **change}, date(2026, 12, 2))


def test_extra_or_missing_inputs_are_refused() -> None:
    with pytest.raises(followup.BadInput):
        followup.build_issue({**GOOD, "rule": "claim_id: required"}, date(2026, 12, 2))
    with pytest.raises(followup.BadInput):
        followup.build_issue({k: v for k, v in GOOD.items() if k != "link"}, date(2026, 12, 2))


def test_the_workflow_uses_workflow_dispatch_and_least_privilege() -> None:
    wf = yaml.safe_load((ROOT / ".github/workflows/claims-followup.yml").read_text("utf-8"))
    triggers = wf.get(True) or wf["on"]  # YAML reads a bare "on" as True
    assert set(triggers) == {"workflow_dispatch"}  # not repository_dispatch, not a push trigger
    assert set(triggers["workflow_dispatch"]["inputs"]) == set(GOOD)
    assert wf["permissions"] == {"contents": "read", "issues": "write"}
    steps = wf["jobs"]["follow-up"]["steps"]
    # inputs go through env: none is interpolated into a shell command
    for step in steps:
        assert "${{ inputs." not in step.get("run", ""), step
    env = wf["jobs"]["follow-up"]["env"]
    assert {k for k in env if k.startswith("INPUT_")} == {f"INPUT_{k.upper()}" for k in GOOD}
