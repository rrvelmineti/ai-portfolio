"""Light-profile minimisation (QA-03, ADR 0025): free-text sample values never reach a model,
and staff-written free text is not part of the assistant's facts."""

from __future__ import annotations

import json

import pytest
from claims_onboarding import service
from claims_onboarding.assistant import facts as fx
from claims_onboarding.mapping.llm import build_prompt
from claims_onboarding.models import FileStatus
from claims_onboarding.privacy import service as privacy
from claims_onboarding.synthetic.dictionary import load_dictionary
from sqlalchemy.orm import Session

from .assistant_helpers import at_ready
from .conftest import Org
from .test_assistant_facts import sheet_for
from .test_service import _client, _file, _sha

NOTE = "Maria Gonzalez called back about the claim"


def test_the_prompt_for_a_free_text_column_has_a_heading_and_no_values() -> None:
    context = {
        "headers": ["Claim Amount", "Adjuster Notes"],
        "sample_rows": [["10.00", NOTE], ["20.00", "Second Person rang"]],
        "no_sample_columns": [1],
    }
    _, payload = build_prompt(context, load_dictionary(), withheld=[])
    columns = json.loads(payload)["columns"]
    assert columns[1]["header"] == "Adjuster Notes" and columns[1]["samples"] == []
    assert NOTE not in payload and "Second Person" not in payload
    assert columns[0]["samples"] == ["10.00", "20.00"]  # structured columns keep their samples


def test_without_the_marker_the_full_profile_keeps_its_samples() -> None:
    context = {"headers": ["Adjuster Notes"], "sample_rows": [[NOTE]]}
    _, payload = build_prompt(context, load_dictionary(), withheld=[])
    assert NOTE in payload  # the full profile may keep scanning, masked upstream


@pytest.mark.parametrize(("mode", "expected"), [("mask", [1]), ("scan", [])])
def test_the_model_context_lists_free_text_columns_on_the_light_profile_only(
    session: Session, org_a: Org, monkeypatch: pytest.MonkeyPatch, mode: str, expected: list[int]
) -> None:
    monkeypatch.setenv("CLAIMS_FREE_TEXT", mode)
    client = _client(session, org_a, "MIN-1")
    file = _file(session, org_a, client, sha256=_sha("MIN-1"))
    privacy.save_report(session, org_a.scope, org_a.analyst, file, {
        "rows": 0, "masked_counts": {},
        "columns": [{"type": "NONE", "masked": False}, {"type": "FREE_TEXT", "masked": True}],
    })  # fmt: skip
    service.transition(session, org_a.scope, org_a.analyst, file.id, FileStatus.MASKED)
    context = privacy.build_model_context(session, org_a.scope, file.id)
    assert context["no_sample_columns"] == expected


def test_a_signoff_reason_is_withheld_from_the_assistant_on_the_light_profile(
    session: Session, org_a: Org, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = at_ready(session, org_a)
    service.sign_off(session, org_a.scope, org_a.manager, file.id, approve=False,
                     reason=f"Ask {NOTE}", return_to=FileStatus.ISSUES_SENT)  # fmt: skip
    for profile, shown in (("full", True), ("light", False)):
        monkeypatch.setenv("DEPLOY_PROFILE", profile)
        text = next(
            f.text for f in sheet_for(session, org_a, file).facts if f.key == "last_signoff"
        )
        assert ("Maria Gonzalez" in text) is shown, profile
        assert (fx.WITHHELD in text) is (not shown), profile
        assert "sign-off was rejected" in text  # the structured fact stays either way
