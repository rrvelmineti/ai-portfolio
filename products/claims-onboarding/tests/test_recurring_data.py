"""The frozen recurring files (``data/recurring``; Phase 8): they regenerate byte for byte, each
has an answer key that matches what is in it, and the evaluation page is exactly what the
checks produce today (the page is a replay, not a number typed in)."""

from __future__ import annotations

import json
from typing import Any

from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.mapping.embed import set_embedder
from claims_onboarding.recurring import evaluate as ev
from claims_onboarding.synthetic import recurring as data
from claims_onboarding.synthetic.dictionary import SYNTHETIC_DIR
from claims_onboarding.synthetic.formats import read
from claims_onboarding.synthetic.generate import build_file
from claims_onboarding.synthetic.profiles import CLIENTS
from sqlalchemy.orm import Session

from .conftest import Org
from .mapping_fakes import FakeEmbedder


def key_of(s: data.Scenario) -> dict[str, Any]:
    path = data.RECURRING_DIR / s.client.slug / f"week{s.week}.recurring.json"
    return json.loads(path.read_text("utf-8"))  # type: ignore[no-any-return]


def test_the_frozen_files_match_a_fresh_generation_and_their_manifest() -> None:
    assert data.check() == []  # same bytes, same keys, same SHA-256s


def test_the_eight_files_are_three_clean_one_near_limit_and_four_planted() -> None:
    kinds = [s.kind for s in data.SCENARIOS]
    assert len(kinds) == 8 and {s.code for s in data.SCENARIOS} == {"CVH", "HHP", "BWB"}
    assert sorted(kinds) == ["added", "clean", "clean", "clean", "date_format", "near_limit",
                             "rename", "spike"]  # fmt: skip
    clean_clients = {s.code for s in data.SCENARIOS if s.kind == "clean"}
    assert clean_clients == {"CVH", "HHP", "BWB"}  # three clean files, three different clients
    for s in data.SCENARIOS:
        key = key_of(s)
        assert key["expected_outcome"] == s.outcome and key["scenario"] == s.id
        planted = bool(key["planted_changes"])
        assert (s.outcome == "exception") == (planted or s.kind == "spike")
        assert (s.outcome == "auto_accepted") == (s.kind in ("clean", "near_limit"))


def test_the_keys_say_what_is_in_each_file() -> None:
    by_id = {s.id: key_of(s) for s in data.SCENARIOS}
    assert (
        by_id["cvh-w4-spike"]["row_ratio"] == 3.0 and by_id["bwb-w5-near-limit"]["row_ratio"] == 1.8
    )
    assert by_id["hhp-w3-rename"]["planted_changes"][0]["to"] == "Rendering NPI"
    assert by_id["bwb-w3-added"]["planted_changes"] == [{"kind": "added", "header": "Network Tier"}]
    assert by_id["hhp-w4-date"]["planted_changes"][0]["to"] == "DD/MM/YYYY"
    for s in data.SCENARIOS:
        path = data.RECURRING_DIR / s.client.slug / f"week{s.week}{s.client.fmt.extension}"
        headers, rows = read(s.client.fmt, path.read_bytes())
        assert len(rows) == key_of(s)["rows"]
        if s.id == "bwb-w3-added":
            assert headers[-1] == "Network Tier" and len(headers) == 17
        if s.id == "hhp-w3-rename":
            assert "Rendering NPI" in headers and "NPI" not in headers


def test_weeks_one_and_two_are_unchanged_by_the_generator_extension() -> None:
    manifest = json.loads((SYNTHETIC_DIR / "manifest.json").read_text("utf-8"))
    for entry in manifest["files"]:
        client = next(c for c in CLIENTS if c.number == entry["client"])
        if client.legacy and entry["week"] == 1:
            continue  # ported once, not generated
        built = build_file(client, entry["week"])
        assert data._sha(built.data) == entry["sha256"], (client.code, entry["week"])  # noqa: SLF001


def test_the_results_page_is_what_the_checks_produce(
    session: Session,
    org_a: Org,
    ingestion: Ingestion,
    monkeypatch: Any,  # noqa: ANN401
) -> None:
    set_embedder(FakeEmbedder())
    monkeypatch.setenv("RECURRING_AUTO_ACCEPT_TENANTS", org_a.tenant.slug)
    try:
        result = ev.evaluate(session, org_a.scope, ingestion, org_a.analyst, org_a.manager)
    finally:
        set_embedder(None)
    s = result["summary"]
    assert s["planted_detected"] == s["planted_changes"] == 24  # every planted change found
    assert s["false_auto_accepts"] == 0 and s["false_exceptions"] == 0
    assert s["clean_auto_accepted"] == s["clean_files"] == 3 and s["clean_review_share_max"] < 0.10
    assert s["near_limit_auto_accepted"] == 1 and s["as_expected"] == s["frozen_files"] == 8
    assert s["week2_auto_accepted"] == 0 and s["clean_files_that_would_call_a_model"] == 0
    committed = json.loads(ev.RESULTS_JSON.read_text("utf-8"))["summary"]
    for key in (
        "planted_changes",
        "planted_detected",
        "false_auto_accepts",
        "false_exceptions",
        "clean_files",
        "clean_auto_accepted",
        "clean_review_share_max",
        "near_limit_auto_accepted",
        "as_expected",
        "week2_auto_accepted",
        "columns_seen",
        "columns_sent_to_a_model",
        "files_that_would_call_a_model",
    ):
        assert s[key] == committed[key], key  # timings differ run to run; everything else must not
    assert ev.RESULTS_MD.read_text("utf-8").count("100% (24/24)") == 1
