"""The mapping evaluation's metric functions and results document, on a tiny fixture with
known answers (no models, no database)."""

from __future__ import annotations

from claims_onboarding.mapping.combine import Suggestion
from claims_onboarding.mapping.evaluate import CONFIDENT, metrics, render
from claims_onboarding.mapping.retrieval import UNMAPPED

TRUTH = ["claim_id", "service_date", "paid_amount"]


def _s(column: int, decision: str, target: str | None, confidence: float) -> Suggestion:
    return Suggestion(column, f"col{column}", decision, target, confidence)


# column 0: right and confident; column 1: wrong and confident; column 2: abstained
FIXTURE = [_s(0, "suggest", "claim_id", 0.95),
           _s(1, "suggest", "member_id", 0.90),
           _s(2, "abstain", None, 0.30)]  # fmt: skip


def test_metrics_on_known_answers_are_exact() -> None:
    m = metrics([(FIXTURE, TRUTH)])
    assert m == {
        "columns": 3,
        "accuracy_on_suggested": 0.5,  # 1 right of 2 suggested
        "abstain_rate": 0.3333,  # 1 of 3 columns
        "wrong_confident_rate": 0.3333,  # 1 of 3 columns, over all columns
        "wrong_confident": 1,
        "wrong": 1,
        "mapped_fields_found": 0.3333,  # 1 of 3 mapped fields found
    }


def test_a_wrong_but_unsure_suggestion_is_wrong_not_wrong_confident() -> None:
    unsure = _s(1, "suggest", "member_id", CONFIDENT - 0.01)
    m = metrics([([FIXTURE[0], unsure, FIXTURE[2]], TRUTH)])
    assert (m["wrong"], m["wrong_confident"], m["wrong_confident_rate"]) == (1, 0, 0.0)
    at_threshold = _s(1, "suggest", "member_id", CONFIDENT)
    assert metrics([([at_threshold], TRUTH)])["wrong_confident"] == 1


def test_files_add_up_and_unmapped_columns_are_not_missed_fields() -> None:
    other_truth = ["claim_id", UNMAPPED]
    other = [_s(0, "suggest", "claim_id", 0.9), _s(1, "abstain", None, 0.1)]
    m = metrics([(FIXTURE, TRUTH), (other, other_truth)])
    assert m["columns"] == 5 and m["abstain_rate"] == 0.4  # 2 of 5
    assert m["accuracy_on_suggested"] == 0.6667  # 2 right of 3 suggested
    assert m["mapped_fields_found"] == 0.5  # 2 of the 4 mapped fields; UNMAPPED isn't one
    # a column the model withholds or finds ambiguous counts as an abstention
    held = [_s(0, "withheld", None, 0.0), _s(1, "ambiguous", "service_date", 0.7)]
    assert metrics([(held, TRUTH)])["abstain_rate"] == 1.0


def test_nothing_suggested_means_no_accuracy_and_no_columns_means_zero_rates() -> None:
    abstained = [_s(i, "abstain", None, 0.0) for i in range(3)]
    m = metrics([(abstained, TRUTH)])
    assert (m["accuracy_on_suggested"], m["abstain_rate"], m["wrong"]) == (None, 1.0, 0)
    empty = metrics([])
    assert (empty["columns"], empty["abstain_rate"], empty["mapped_fields_found"]) == (0, 0.0, 0.0)


def _report(m: dict[str, object]) -> dict[str, object]:
    return {
        "configs": {"heuristics+retrieval": {"dev": m, "heldout": m | {"latency_ms_p50": 120,
                    "input_tokens_per_file": 900, "output_tokens_per_file": 150}}},
        "learning": {"heuristics+retrieval": {"dev": {"with_approvals": m},
                                              "heldout": {"without_approvals": m}}},
        "injection": {"gemini-35-flash-lite": {"files": 10, "other_columns_changed": 0,
                      "planted_column_withheld": 9, "planted_column_mapped_to_claim_id": 0,
                      "extra_claim_id_suggestions": 0}},
        "masking_effect": {"heuristics+retrieval": {"dev": {"default_deny": m}}},
        "privacy": "Zero unmasked PII columns.",
        "pending": ["held-out run"],
    }  # fmt: skip


def test_results_document_shows_the_fixture_numbers() -> None:
    m = metrics([(FIXTURE, TRUTH)])
    doc = render(_report(m))
    assert doc.startswith("# Column mapping results")
    assert "**Pending:** held-out run." in doc
    # the dev row: accuracy, abstain, bold wrong-confident with its count, fields found
    assert (
        "| heuristics+retrieval | development | 50.0% | 33.3% | **33.3%** (1) | 33.3% | - | - |"
        in doc
    )
    # the held-out row carries latency and tokens
    held_out = "| heuristics+retrieval | held out | 50.0% | 33.3% | **33.3%** (1) | 33.3% |"
    assert held_out + " 120 | 900/150 |" in doc
    assert (
        "| heuristics+retrieval | development | with approvals | 50.0% | 33.3% | 33.3% | 33.3% |"
        in doc
    )
    assert "| heuristics+retrieval | held out | without approvals | 50.0% |" in doc
    assert "| gemini-35-flash-lite | 10 | 0 | 9 | 0 | 0 |" in doc
    assert "| heuristics+retrieval | development | default-deny | 50.0% |" in doc
    assert "## Privacy: default-deny masking\n\nZero unmasked PII columns." in doc
    assert doc.endswith("\n")


def test_results_document_says_n_a_when_nothing_was_suggested() -> None:
    m = metrics([([_s(0, "abstain", None, 0.0)], TRUTH[:1])])
    doc = render(_report(m) | {"masking_effect": None, "privacy": "", "pending": []})
    assert "| development | n/a | 100.0% | **0.0%** (0) | 0.0% |" in doc
    assert (
        "Pending" not in doc and "## Privacy" not in doc and "## Effect of default-deny" not in doc
    )
