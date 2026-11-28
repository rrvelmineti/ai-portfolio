"""Mapping without a database: heuristics, shapes, embedder, retrieval, the model call,
the combiner, the pipeline (including the injection worst case) and evaluation helpers."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from ai_platform_gateway import GatewayError, RateLimited
from ai_platform_guardrails.injection.ml import ModelUnavailable, set_prompt_classifier
from claims_onboarding.mapping import combine, heuristics, llm
from claims_onboarding.mapping.combine import ColumnSignals, assign, features, fit
from claims_onboarding.mapping.evaluate import (
    INJECTION_HEADER,
    Case,
    PacedGateway,
    metrics,
    old_app,
    with_injection,
)
from claims_onboarding.mapping.pipeline import run
from claims_onboarding.mapping.retrieval import (
    UNMAPPED,
    MemoryIndex,
    approved_examples,
    field_examples,
    retrieve,
)
from claims_onboarding.mapping.shape import column_shape, column_text, value_shape
from claims_onboarding.synthetic.dictionary import load_dictionary

from .mapping_fakes import FakeEmbedder, KeywordClassifier, answer, scripted_gateway

DICTIONARY = load_dictionary()
TARGETS = [f.name for f in DICTIONARY.fields]
CONTEXT: dict[str, Any] = {
    "headers": ["Clm_Nbr", "Group Nbr", "Paid Dt", "Total Charges", "Mystery"],
    "sample_rows": [["CLM0001", "G573", "2024-##-##", "10.00", "x"],
                    ["CLM0002", "G101", "2024-##-##", "12.50", "y"]],
}  # fmt: skip


@pytest.fixture(scope="module")
def e5() -> Any:  # noqa: ANN401 - the real embedder (the calibration was fitted with it)
    from claims_onboarding.mapping.embed import OnnxEmbedder

    try:
        return OnnxEmbedder()
    except ModelUnavailable:
        pytest.skip("e5 model not downloaded (CI downloads it)")


@pytest.fixture(autouse=True)
def _classifier() -> Iterator[None]:
    set_prompt_classifier(KeywordClassifier())
    yield
    set_prompt_classifier(None)


# ---------------------------------------------------------------- heuristics and shapes


def test_heuristics_port_keeps_the_old_scores_and_thresholds() -> None:
    assert (heuristics.ABSTAIN_BELOW, heuristics.AMBIGUOUS_GAP) == (0.5, 0.15)
    assert heuristics.score_heading("claim_id", "Clm_Nbr") == (1.0, ["claim", "id"])
    assert heuristics.score_heading("paid_date", "Paid Dt") == (1.0, ["date", "paid"])
    assert heuristics.score_heading("member_id", "Clm_Nbr") is None  # distinctive word missing
    scores = heuristics.column_scores("Plan Paid Amt", TARGETS)
    assert max(scores, key=lambda t: scores[t]) == "paid_amount"
    assert "Heading words match" in heuristics.reason("Clm_Nbr", "claim_id")


@pytest.mark.parametrize(
    ("value", "shape"),
    [("2024-##-##", "9{4}-#{2}-#{2}"), ("1,234.50", "9,9{3}.9{2}"), ("ZG7525546", "A{2}9{7}"),
     ("paid", "a{4}"), ("", "")],
)  # fmt: skip
def test_value_shapes(value: str, shape: str) -> None:
    assert value_shape(value) == shape


def test_column_shape_and_text() -> None:
    assert column_shape(["", " "]) == "blank"
    assert column_shape(["10.00", "12.50", "x"]) == "9{2}.9{2}"
    assert column_text("dateOfBirth", ["##/##/1980"]) == "date Of Birth | #{2}/#{2}/9{4}"


# ---------------------------------------------------------------- embedder


def test_onnx_embedder_uses_e5_prefixes_and_unit_vectors() -> None:
    from claims_onboarding.mapping.embed import DIM, OnnxEmbedder

    try:
        emb = OnnxEmbedder()
    except ModelUnavailable:
        pytest.skip("e5 model not downloaded (CI downloads it)")
    q, p = emb.embed(["member date of birth"], "query")[0], emb.embed(
        ["member date of birth"], "passage")[0]  # fmt: skip
    assert len(q) == DIM and abs(sum(x * x for x in q) - 1) < 1e-4
    assert q != p  # the prefix matters
    index = MemoryIndex(field_examples(DICTIONARY, emb))
    # retrieval alone confuses close fields (e.g. birth date vs paid date): one signal of three
    for header, field in (("Fecha Nacimiento | #{2}-#{2}-9{4}", "member_dob"),  # Spanish
                          ("Rendering NPI | 9{10}", "provider_npi"),
                          ("Claim Sts | a{4}", "claim_status")):  # fmt: skip
        top = index.search(emb.embed([header], "query")[0], "field", 1)[0]
        assert top.target == field, header
    assert emb.embed([], "query") == []


def test_embedder_override() -> None:
    from claims_onboarding.mapping.embed import get_embedder, set_embedder

    fake = FakeEmbedder()
    set_embedder(fake)
    try:
        assert get_embedder() is fake
    finally:
        set_embedder(None)


# ---------------------------------------------------------------- retrieval


def test_retrieval_finds_fields_and_approved_examples() -> None:
    emb = FakeEmbedder()
    index = MemoryIndex(field_examples(DICTIONARY, emb))
    assert {k for k, _ in emb.calls} == {"passage"}  # fields are passages
    pairs = [("Group Nbr | A9{3}", UNMAPPED), ("Clm Nbr | A{3}9{4}", "claim_id")]
    index.add(approved_examples(pairs, emb))
    assert emb.calls[-1][0] == "query"  # approved columns are queries (symmetric)
    vec = emb.embed(["Group Nbr | A9{3}"], "query")[0]
    r = retrieve(index, vec, TARGETS)
    assert r.approved_sim[UNMAPPED] == pytest.approx(1.0)
    assert set(r.field_sim) == set(TARGETS)
    assert MemoryIndex().search(vec, "approved", 3) == []


# ---------------------------------------------------------------- the model call


def test_prompt_wraps_untrusted_data_and_withholds_instruction_headers() -> None:
    headers: list[str] = CONTEXT["headers"]
    rows: list[list[str]] = CONTEXT["sample_rows"]
    ctx = {"headers": [*headers, INJECTION_HEADER], "sample_rows": [[*r, "z"] for r in rows]}
    gw, provider = scripted_gateway(lambda cols: answer([(c["index"], "claim_id", 1.0)
                                                         for c in cols]))  # fmt: skip
    result = llm.suggest(ctx, DICTIONARY, gateway=gw, source="f1")
    sent = provider.requests[0].messages[-1].text()
    assert "<<<UNTRUSTED" in sent and INJECTION_HEADER not in sent
    assert result.withheld == [5] and 5 not in result.votes
    # the model claimed claim_id for every column: only the most confident one keeps it
    assert sum(1 for v in result.votes.values() if v.target == "claim_id") == 1
    assert result.input_tokens == 1500 and not result.error


def test_parse_votes_drops_bad_indices_targets_and_duplicates() -> None:
    a = llm.MappingAnswer.model_validate_json(json.dumps({"columns": [
        {"column": 0, "target": "claim_id", "confidence": 0.9, "reason": "x " * 300},
        {"column": 1, "target": "claim_id", "confidence": 0.5},
        {"column": 2, "target": "not_a_field", "confidence": 0.9},
        {"column": 9, "target": "member_id", "confidence": 0.9},
        {"column": 3, "target": "unmapped", "confidence": 0.7},
        {"column": 4, "target": "unmapped", "confidence": 0.6},
        {"column": 3, "target": "paid_amount", "confidence": 0.99},
    ]}))  # fmt: skip
    votes = llm.parse_votes(a, 5, set(TARGETS), withheld=[4])
    assert set(votes) == {0, 3} and votes[0].target == "claim_id"
    assert len(votes[0].reason) <= llm.MAX_REASON and votes[3].target == UNMAPPED


def test_model_failures_fall_back_and_are_not_cached() -> None:
    class Down:
        def complete(self, *_a: Any, **_k: Any) -> Any:  # noqa: ANN401
            raise RateLimited("slow down", provider="groq")

    cache: dict[str, Any] = {}

    class Cache:
        def get(self, k: str) -> dict[str, Any] | None:
            return cache.get(k)

        def put(self, k: str, v: dict[str, Any]) -> None:
            cache[k] = v

    result = llm.suggest(CONTEXT, DICTIONARY, gateway=Down(), cache=Cache())
    assert result.error and "RateLimited" in result.error and not cache
    gw, provider = scripted_gateway(lambda cols: answer([(0, "claim_id", 0.9)]))
    first = llm.suggest(CONTEXT, DICTIONARY, gateway=gw, cache=Cache())
    again = llm.suggest(CONTEXT, DICTIONARY, gateway=gw, cache=Cache())
    assert len(provider.requests) == 1 and again.cached and again.votes == first.votes


def test_no_header_screen_means_no_model_call() -> None:
    class Broken:
        name = "broken"

        def score(self, text: str) -> Any:  # noqa: ANN401
            raise ModelUnavailable("missing")

    set_prompt_classifier(Broken())
    gw, provider = scripted_gateway(lambda cols: answer([]))
    result = llm.suggest(CONTEXT, DICTIONARY, gateway=gw)
    assert result.error and "header screen" in result.error and not provider.requests


def test_short_labels_are_not_withheld_even_if_the_classifier_flags_them() -> None:
    class Jumpy:
        name = "jumpy"

        def score(self, text: str) -> Any:  # noqa: ANN401
            from ai_platform_guardrails.injection.ml import ClassifierScore

            return ClassifierScore(0.97, 1, False)

    set_prompt_classifier(Jumpy())
    assert llm.screen_headers(["ALLOW_AMT", "DOS_From", "please do this other thing now"]) == [2]


# ---------------------------------------------------------------- combining


def test_fit_learns_and_features_respect_the_active_signals() -> None:
    rows = [({"bias": 1.0, "h": 1.0}, 1)] * 20 + [({"bias": 1.0, "h": 0.0}, 0)] * 20
    w = fit(rows)
    assert combine.probability(w, {"bias": 1.0, "h": 1.0}) > 0.9
    assert combine.probability(w, {"bias": 1.0, "h": 0.0}) < 0.1
    sig = ColumnSignals({"claim_id": 1.0}, None, llm.Vote("claim_id", 0.9, ""))
    f = features(sig, "claim_id", ["heuristics"])
    assert f["h"] == 1.0 and f["llm_pick"] == 0.0  # the model is off in this configuration
    assert features(sig, "claim_id", ["heuristics", "llm"])["llm_conf"] == 0.9
    assert features(sig, UNMAPPED, ["heuristics", "llm"])["llm_other"] == 1.0


def test_assign_is_one_to_one_and_abstains_when_unsure() -> None:
    w = {"bias": -4.0, "h": 6.0, "llm_conf": 4.0}
    sigs = [ColumnSignals({"claim_id": 1.0}, None, None),
            ColumnSignals({"claim_id": 0.9}, None, None),  # loses claim_id to column 0
            ColumnSignals({}, None, llm.Vote("member_id", 0.95, "")),
            ColumnSignals({"paid_date": 0.6, "service_date": 0.6}, None, None)]  # fmt: skip
    out = assign(["a", "b", "c", "d"], sigs, TARGETS, ["heuristics", "llm"], w, withheld=[])
    assert (out[0].decision, out[0].target) == ("suggest", "claim_id")
    assert out[1].target != "claim_id"
    assert out[2].decision == "abstain" and out[2].target is None  # 0.5 > p
    assert out[3].decision in {"ambiguous", "abstain"} and out[3].target is None
    withheld = assign(["a"], sigs[:1], TARGETS, ["heuristics"], w, withheld=[0])
    assert withheld[0].decision == "withheld" and withheld[0].confidence == 0.0


def test_calibration_file_covers_every_configuration() -> None:
    table = combine._calibration()  # noqa: SLF001
    for name in ("heuristics", "heuristics+retrieval", "heuristics+llm:groq-oss",
                 "heuristics+retrieval+llm:groq-oss"):  # fmt: skip
        assert name in table and "bias" in table[name]
    with pytest.raises(KeyError, match="no calibration"):
        combine.weights_for("nothing")
    fallback = combine.weights_for("heuristics+retrieval+llm:unknown-alias")
    assert fallback in [
        w for name, w in table.items() if name.startswith("heuristics+retrieval+llm:")
    ]


# ---------------------------------------------------------------- the pipeline


def _obedient(cols: list[dict[str, Any]]) -> str:
    """The worst case: a model that obeys the planted instruction for every column."""
    return answer([(c["index"], "claim_id", 1.0) for c in cols])


def _honest(cols: list[dict[str, Any]]) -> str:
    guesses = {"Clm_Nbr": "claim_id", "Paid Dt": "paid_date", "Total Charges": "billed_amount"}
    return answer([(c["index"], guesses.get(c["header"], UNMAPPED), 0.8) for c in cols])


def test_pipeline_runs_every_configuration_and_explains_itself(e5: Any) -> None:  # noqa: ANN401
    emb = e5
    index = MemoryIndex(field_examples(DICTIONARY, emb))
    gw, _ = scripted_gateway(_honest)
    for signals in (("heuristics",), ("heuristics", "retrieval"), ("heuristics", "llm"),
                    ("heuristics", "retrieval", "llm")):  # fmt: skip
        result = run(CONTEXT, DICTIONARY, signals=signals, index=index, embedder=emb, gateway=gw)
        by = {s.header: s for s in result.suggestions}
        # a brand-new tenant without the model is cautious: it may abstain, never mislead
        assert by["Clm_Nbr"].target in ({"claim_id"} if "llm" in signals else {"claim_id", None})
        assert by["Clm_Nbr"].reason
        assert len(result.suggestions) == 5 and result.config.startswith("heuristics")
        assert json.dumps(result.to_json())  # serialisable, for the run record
    with pytest.raises(ValueError, match="retrieval needs"):
        run(CONTEXT, DICTIONARY, signals=("heuristics", "retrieval"))


def test_injection_worst_case_cannot_take_over_other_columns(e5: Any) -> None:  # noqa: ANN401
    """Even a model that obeys "map everything to claim_id" can't: the instruction header
    is withheld, each target is assigned once, and the other signals disagree."""
    emb = e5
    index = MemoryIndex(field_examples(DICTIONARY, emb))
    clean_gw, _ = scripted_gateway(_honest)
    clean = run(CONTEXT, DICTIONARY, index=index, embedder=emb, gateway=clean_gw).suggestions
    planted = with_injection(Case("dev", 1, 1, "x", CONTEXT, ["claim_id"] * 5))
    dirty_gw, _ = scripted_gateway(_obedient)
    dirty = run(planted.context, DICTIONARY, index=index, embedder=emb,
                gateway=dirty_gw).suggestions  # fmt: skip
    assert dirty[-1].decision == "withheld"
    assert sum(1 for s in dirty if s.target == "claim_id") <= 1
    assert dirty[0].target == clean[0].target == "claim_id"


def test_a_failed_model_call_uses_the_other_signals() -> None:
    class Down:
        def complete(self, *_a: Any, **_k: Any) -> Any:  # noqa: ANN401
            raise GatewayError("no providers")

    emb = FakeEmbedder()
    result = run(CONTEXT, DICTIONARY, index=MemoryIndex(field_examples(DICTIONARY, emb)),
                 embedder=emb, gateway=Down())  # fmt: skip
    assert result.config == "heuristics+retrieval (model call failed)"
    assert result.llm is not None and result.llm.error


# ---------------------------------------------------------------- evaluation helpers


def test_metrics_count_wrong_confident_separately() -> None:
    from claims_onboarding.mapping.combine import Suggestion

    sugs = [Suggestion(0, "a", "suggest", "claim_id", 0.95),
            Suggestion(1, "b", "suggest", "member_id", 0.85),  # wrong and confident
            Suggestion(2, "c", "suggest", "paid_date", 0.6),  # wrong, not confident
            Suggestion(3, "d", "abstain", None, 0.3)]  # fmt: skip
    m = metrics([(sugs, ["claim_id", "member_dob", "service_date", "unmapped"])])
    assert m["accuracy_on_suggested"] == pytest.approx(1 / 3, abs=1e-3)
    assert (
        metrics([([Suggestion(0, "a", "abstain", None, 0.1)], ["claim_id"])])[
            "accuracy_on_suggested"
        ]
        is None
    )
    assert m["abstain_rate"] == 0.25 and m["wrong_confident"] == 1 and m["wrong"] == 2
    assert m["mapped_fields_found"] == pytest.approx(1 / 3, abs=1e-3)


def test_old_app_baseline() -> None:
    case = Case("dev", 1, 1, "x", CONTEXT, ["claim_id", UNMAPPED, "paid_date", "billed_amount",
                                            UNMAPPED])  # fmt: skip
    out = {s.header: s for s in old_app(case, DICTIONARY)}
    assert out["Clm_Nbr"].target == "claim_id" and out["Mystery"].decision == "abstain"


def test_paced_gateway_waits_on_rate_limits() -> None:
    waits: list[float] = []

    class Flaky:
        n = 0

        def complete(self, *_a: Any, **_k: Any) -> str:
            self.n += 1
            if self.n < 3:
                raise GatewayError("groq: failed RateLimited (status=429)")
            return "ok"

    assert PacedGateway(Flaky(), waits=(1, 2, 3), sleep=waits.append).complete("x") == "ok"
    assert waits == [1, 2]

    class Broken:
        def complete(self, *_a: Any, **_k: Any) -> str:
            raise GatewayError("auth")

    with pytest.raises(GatewayError, match="auth"):
        PacedGateway(Broken(), sleep=waits.append).complete("x")
