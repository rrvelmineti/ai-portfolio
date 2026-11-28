"""The rules engine without a database: agreement with the Phase 2 checker on all 26
files, the client 1 baseline, rule text and validation, semantics, the as-of date,
performance, and AI-suggested rules (with a fake model)."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import pytest
from claims_onboarding.rules import evaluate as rules_eval
from claims_onboarding.rules.engine import (
    Context,
    Rule,
    RuleError,
    builtin_rules,
    evaluate,
    parse_text,
    rule_key,
    validate,
)
from claims_onboarding.rules.suggest import profile, suggest
from claims_onboarding.synthetic.dictionary import load_dictionary

DICTIONARY = load_dictionary()
FIELDS = DICTIONARY.names
CTX = Context("YYYY-MM-DD", "plain", date(2026, 11, 1))


@pytest.fixture(scope="module")
def files() -> list[rules_eval.FileData]:
    return rules_eval.load_files()


# ---------------------------------------------------------------- ground truth


def test_engine_agrees_with_the_checker_on_all_26_files(files: list[rules_eval.FileData]) -> None:
    result = rules_eval.agreement(files)
    assert result["files"] == 26 and result["keyed_errors"] > 600
    assert result["disagreeing_files"] == []


def test_client_1_still_gives_the_original_52_plus_4_derived(
    files: list[rules_eval.FileData],
) -> None:
    c1 = rules_eval.agreement(files)["client1_week1"]
    assert c1 == {"legacy": 52, "derived_paid_date": 4, "found": 56}


def test_performance_budget_100k_rows(files: list[rules_eval.FileData]) -> None:
    perf = rules_eval.performance(files)
    assert perf["rows"] == 100_000 and perf["within_budget"], perf
    assert perf["seconds"] <= rules_eval.BUDGET_100K_S and perf["peak_memory_mb"] > 0


# ---------------------------------------------------------------- rule text and validation


def test_every_builtin_rule_round_trips_through_plain_language() -> None:
    rules = builtin_rules(DICTIONARY)
    assert len(rules) == sum(len(f.rules) for f in DICTIONARY.fields)
    for r in rules:
        again = parse_text(r.field, r.text(), r.severity)
        assert again == r, r.text()
    date_rule = next(r for r in rules if r.type == "date")
    assert date_rule.text() == "date client" and date_rule.text("MM/DD/YYYY") == "date MM/DD/YYYY"
    assert len({rule_key(r) for r in rules}) == len(rules)


@pytest.mark.parametrize(
    ("text", "rule_type", "params"),
    [
        ("exactly 10 digits", "length", {"digits": 10}),
        ("exactly 5 characters", "length", {"chars": 5}),
        ("one of paid / denied", "one_of", {"values": ["paid", "denied"]}),
        ("not after paid_date", "not_after", {"field": "paid_date"}),
        ("between 0 and 50000", "between", {"min": "0", "max": "50000"}),
        ("date DD/MM/YYYY", "date", {"format": "DD/MM/YYYY"}),
    ],
)
def test_plain_language_parses(text: str, rule_type: str, params: dict[str, Any]) -> None:
    r = parse_text("billed_amount" if rule_type == "between" else "service_date", text)
    assert (r.type, dict(r.params)) == (rule_type, params) and r.text() == text


@pytest.mark.parametrize(
    "rule",
    [
        Rule("claim_id", "nonsense"),
        Rule("claim_id", "required", {"x": 1}),
        Rule("claim_id", "required", {}, "fatal"),
        Rule("not_a_field", "required"),
        Rule("claim_id", "length", {"chars": 0}),
        Rule("claim_id", "length", {"chars": 5, "digits": 5}),
        Rule("claim_id", "length", {"chars": True}),
        Rule("claim_status", "one_of", {"values": []}),
        Rule("claim_status", "one_of", {"values": ["a/b"]}),
        Rule("billed_amount", "between", {"min": "9", "max": "1"}),
        Rule("billed_amount", "between", {"min": "x", "max": "1"}),
        Rule("paid_date", "not_before", {"field": "paid_date"}),
        Rule("paid_date", "not_before", {"field": "nowhere"}),
        Rule("paid_date", "date", {"format": "DD.MM.YY"}),
    ],
)
def test_builder_validation_rejects_bad_rules(rule: Rule) -> None:
    with pytest.raises(RuleError):
        validate(rule, FIELDS)


def test_unknown_text_is_refused() -> None:
    with pytest.raises(RuleError, match="not a rule"):
        parse_text("claim_id", "must be lovely")


# ---------------------------------------------------------------- semantics


def _run(columns: dict[str, list[str]], *rules: Rule, ctx: Context = CTX) -> list[list[int]]:
    return [o.rows for o in evaluate(columns, list(rules), ctx, DICTIONARY)]


def test_blank_values_fail_only_required() -> None:
    cols = {"claim_id": ["", "A1"], "paid_date": ["", "bad"]}
    assert _run(
        cols,
        Rule("claim_id", "required"),
        Rule("paid_date", "date", {"format": "client"}),
        Rule("claim_id", "length", {"chars": 5}),
    ) == [[1], [2], [2]]


def test_unique_flags_later_repeats_case_insensitively() -> None:
    assert _run({"claim_id": ["a1", "B2", "A1", "", "", "b2"]}, Rule("claim_id", "unique")) == [
        [3, 6]
    ]


def test_cross_field_rules_skip_values_that_dont_parse() -> None:
    cols = {
        "service_date": ["2026-01-10", "2026-01-10", "nope", "2026-01-10"],
        "paid_date": ["2026-01-09", "2026-01-11", "2026-01-01", "bad"],
    }
    assert _run(
        cols,
        Rule("paid_date", "not_before", {"field": "service_date"}),
        Rule("service_date", "not_after", {"field": "paid_date"}),
    ) == [[1], [1]]


def test_not_future_uses_the_as_of_date_never_the_clock() -> None:
    cols = {"service_date": ["2026-10-31", "2026-11-02"]}
    rule = Rule("service_date", "not_future")
    assert _run(cols, rule) == [[2]]
    # a re-run a year later with the same as-of date gives the same result
    assert _run(cols, rule, ctx=Context("YYYY-MM-DD", "plain", CTX.as_of)) == [[2]]
    assert _run(cols, rule, ctx=Context("YYYY-MM-DD", "plain", date(2027, 11, 1))) == [[]]


def test_amount_styles_lengths_and_between() -> None:
    cur = Context("YYYY-MM-DD", "currency", CTX.as_of)
    cols = {
        "billed_amount": ["$1,200.50", "-$3.00", "12,00", "60000"],
        "provider_npi": ["1234567893", "12345", "123456789O"],
    }
    assert _run(
        {"billed_amount": cols["billed_amount"]},
        Rule("billed_amount", "number"),
        Rule("billed_amount", "not_negative"),
        Rule("billed_amount", "between", {"min": "0", "max": "50000"}),
        ctx=cur,
    ) == [[3], [2], [2, 4]]
    assert _run(
        {"provider_npi": cols["provider_npi"]}, Rule("provider_npi", "length", {"digits": 10})
    ) == [[2, 3]]


def test_missing_fields_are_reported_as_skipped() -> None:
    out = evaluate(
        {"claim_id": ["1"]},
        [Rule("member_id", "required"), Rule("claim_id", "not_before", {"field": "paid_date"})],
        CTX,
        DICTIONARY,
    )
    assert [o.skipped for o in out] == ["field not mapped", "paid_date not mapped"]
    out = evaluate(
        {"paid_date": ["2026-01-01"]},
        [Rule("paid_date", "not_before", {"field": "service_date"})],
        CTX,
        DICTIONARY,
    )
    assert out[0].skipped == "service_date not mapped"


def test_context_rejects_unknown_formats() -> None:
    with pytest.raises(RuleError):
        Context("DD.MM.YY", "plain", CTX.as_of)


# ---------------------------------------------------------------- AI suggestions


class FakeModel:
    """Answers with fixed proposals and records what it was sent."""

    def __init__(self, proposals: list[dict[str, Any]]) -> None:
        self.proposals = proposals
        self.prompts: list[str] = []

    def complete(self, prompt: str, alias: str, **_: Any) -> Any:  # noqa: ANN401
        from claims_onboarding.rules.suggest import Proposals

        self.prompts.append(prompt)

        class Out:
            parsed = Proposals.model_validate({"rules": self.proposals})
            model, input_tokens, output_tokens, latency_ms = "fake", 100, 50, 12.0

        return Out()


PROPOSALS = [
    {
        "field": "billed_amount",
        "type": "between",
        "params": {"min": "0", "max": "3000"},
        "severity": "warning",
        "reason": "outliers",
    },
    {"field": "claim_id", "type": "required", "params": {}, "severity": "blocker"},  # duplicate
    {
        "field": "paid_amount",
        "type": "not_greater_than",
        "params": {"field": "allowed_amount"},
        "severity": "warning",
    },
    {"field": "member_id", "type": "nonsense", "params": {}, "severity": "blocker"},  # invalid
    {"field": "procedure_code", "type": "length", "params": {"chars": 5}, "severity": "blocker"},
    {"field": "claim_id", "type": "unique", "params": {}, "severity": "warning"},  # variant
]


def test_suggestions_are_validated_deduplicated_and_see_only_masked_data(
    files: list[rules_eval.FileData],
) -> None:
    f = files[0]
    model = FakeModel(PROPOSALS)
    res = suggest(
        profile(f.masked), DICTIONARY, builtin_rules(DICTIONARY), alias="fake", gateway=model
    )
    assert res.invalid == 1 and not res.error
    # exact duplicates (claim_id required, procedure_code length) are hidden, only counted
    assert res.hidden_duplicates == 2
    assert [(s.rule.field, s.rule.type, s.variant) for s in res.suggestions] == [
        ("billed_amount", "between", False),
        ("paid_amount", "not_greater_than", False),
        ("claim_id", "unique", True),  # same check, different severity: shown as a variant
    ]
    sent = model.prompts[0]
    assert "<<<UNTRUSTED" in sent
    for field in ("claim_id", "member_id"):  # identifiers: originals never sent
        assert not any(v in sent for v in f.originals[field][:50] if len(v) >= 6)


def test_suspicious_means_more_than_20_percent_of_rows() -> None:
    from claims_onboarding.rules.suggest import SUSPICIOUS_LABEL, is_suspicious

    assert SUSPICIOUS_LABEL == "suspicious: review carefully"
    assert not is_suspicious(20, 100) and is_suspicious(21, 100)
    assert not is_suspicious(0, 0)


def test_suggestion_model_errors_are_reported_not_raised() -> None:
    from ai_platform_gateway import GatewayError

    class Down:
        def complete(self, *_a: Any, **_k: Any) -> Any:  # noqa: ANN401
            raise GatewayError("down")

    res = suggest({}, DICTIONARY, [], alias="x", gateway=Down())
    assert res.error and "GatewayError" in res.error and res.suggestions == []


def test_suggestion_scoring_splits_hits_false_positives_and_unverified(
    files: list[rules_eval.FileData],
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,  # noqa: ANN401
) -> None:
    monkeypatch.setattr(rules_eval, "CACHE_PATH", tmp_path / "cache.json")
    report = rules_eval.suggestions(files[:2], ["fake"], gateway=FakeModel(PROPOSALS))
    c = report["fake"]["clients"]["1"]
    assert all("cells" in u for u in report["fake"]["top_unverified"])
    assert c["files"] == 2 and c["invalid"] == 2 and c["hidden_duplicates"] == 4
    assert c["variants"] == 2 and c["new_rules"] == 4  # two new rules per file
    # "billed_amount between 0 and 3000" flags most rows of these files: suspicious
    assert c["suspicious"] >= 1
    assert any(
        "suspicious: review carefully" in u["rule"] for u in report["fake"]["top_unverified"]
    )
    tokens = report["fake"]["tokens"]
    assert [t["input_tokens"] for t in tokens["per_file"]] == [100, 100]
    assert tokens["total"] == 300 and tokens["mean_per_file"] == 150
    assert c["hits"] + c["false_positives"] + c["unverified"] > 0
    assert c["unverified"] > 0  # "between" is a check the keys don't cover
    assert c["precision"] is None or 0 <= c["precision"] <= 1
    assert 0 <= c["recall"] <= 1
    assert "## AI-suggested rules" in rules_eval.render(
        {
            "agreement": rules_eval.agreement(files[:1]),
            "performance": {
                "rules": 1,
                "rows": 1,
                "seconds": 0.1,
                "seconds_per_10k_rows": 0.1,
                "budget_seconds": 10,
                "within_budget": True,
                "peak_memory_mb": 1.0,
            },
            "suggestions": report,
            "pending": ["x"],
        }
    )
    assert json.dumps(report)
