"""SENSITIVE_DATA_MODE fails closed (ADR 0024) and the committed results are consistent."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from ai_platform_guardrails.independent import FP_MAX, RECALL_MIN, load_samples, score_names
from ai_platform_guardrails.sensitive import (
    DEFAULT_RESULTS,
    SensitiveDataRefused,
    check_sensitive_mode,
    sensitive_mode_on,
)

ROOT = Path(__file__).resolve().parents[3]


def write(tmp_path: Path, **over: object) -> Path:
    entry: dict[str, Any] = {
        "names": 545,
        "clean_documents": 150,
        "recall": 0.97,
        "false_positive_rate": 0.02,
    }
    entry.update(over)
    path = tmp_path / "r.json"
    path.write_text(json.dumps({"results": {"en_core_web_lg": entry}}))
    return path


def test_off_by_default_and_a_bad_value_is_refused() -> None:
    assert sensitive_mode_on({}) is False
    check_sensitive_mode({})  # a no-op
    with pytest.raises(SensitiveDataRefused, match="'on' or 'off'"):
        sensitive_mode_on({"SENSITIVE_DATA_MODE": "yes"})


def test_on_needs_a_result_that_meets_both_thresholds(tmp_path: Path) -> None:
    env = {"SENSITIVE_DATA_MODE": "on", "SENSITIVE_DATA_BAA_SIGNED": "true"}
    check_sensitive_mode(env, write(tmp_path))  # good score + BAA: allowed
    with pytest.raises(SensitiveDataRefused, match="recall"):
        check_sensitive_mode(env, write(tmp_path, recall=0.84))
    with pytest.raises(SensitiveDataRefused, match="false-positive"):
        check_sensitive_mode(env, write(tmp_path, false_positive_rate=0.13))
    with pytest.raises(SensitiveDataRefused, match="too small"):
        check_sensitive_mode(env, write(tmp_path, names=20))
    with pytest.raises(SensitiveDataRefused, match="missing it"):
        check_sensitive_mode(env | {"GUARDRAILS_SPACY_MODEL": "other"}, write(tmp_path))
    with pytest.raises(SensitiveDataRefused, match="missing it"):
        check_sensitive_mode(env, tmp_path / "absent.json")  # fail closed


def test_a_good_score_still_needs_the_baa(tmp_path: Path) -> None:
    with pytest.raises(SensitiveDataRefused, match="BAA"):
        check_sensitive_mode({"SENSITIVE_DATA_MODE": "on"}, write(tmp_path))


def test_the_committed_profiles_do_not_meet_the_bar_so_real_data_is_refused() -> None:
    stored = json.loads(DEFAULT_RESULTS.read_text("utf-8"))["results"]
    assert set(stored) >= {"en_core_web_lg", "en_core_web_sm"}
    for model, r in stored.items():
        assert r["meets_threshold"] is (
            r["recall"] >= RECALL_MIN and r["false_positive_rate"] <= FP_MAX
        ), model
    env = {"SENSITIVE_DATA_MODE": "on", "SENSITIVE_DATA_BAA_SIGNED": "true"}
    for model in stored:
        if not stored[model]["meets_threshold"]:
            with pytest.raises(SensitiveDataRefused):
                check_sensitive_mode(env | {"GUARDRAILS_SPACY_MODEL": model})


def test_the_frozen_set_matches_its_manifest_and_the_results() -> None:
    directory = ROOT / "eval" / "independent_names"
    samples, manifest = load_samples(directory)
    body = (directory / "names.jsonl").read_bytes()
    assert hashlib.sha256(body).hexdigest() == manifest["frozen_file_sha256"]
    results = json.loads(DEFAULT_RESULTS.read_text("utf-8"))
    assert results["set_sha256"] == manifest["frozen_file_sha256"]  # scored on this very set
    assert manifest["license"] == "Apache-2.0" and (directory / "LICENSE-2.0.txt").is_file()
    assert sum(len(s["names"]) for s in samples) == manifest["name_spans"]
    kinds = {s["kind"] for s in samples}
    assert kinds == {"names", "clean"}
    assert all(s["names"] == [] for s in samples if s["kind"] == "clean")


def test_scoring_counts_a_partly_masked_name_as_a_miss() -> None:
    text = "Please contact Maria Gonzalez today."
    sample = {"id": "t", "kind": "names", "domain": "x", "text": text,
              "names": [{"start": 15, "end": 31}], "other": []}  # fmt: skip
    clean = {"id": "c", "kind": "clean", "domain": "x", "text": "The weather is fine.",
             "names": [], "other": []}  # fmt: skip
    result = score_names([sample, clean])
    assert result["names"] == 1 and result["fully_masked"] + result["partly_visible"] \
        + result["not_masked"] == 1  # fmt: skip
    assert result["clean_documents"] == 1
