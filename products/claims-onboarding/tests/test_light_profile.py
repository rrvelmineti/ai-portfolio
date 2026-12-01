"""The light deployment profile (ADR 0008): Gemini embeddings through the gateway, whole-value
masking of free-text columns, the profile's own results on the home screen."""

from __future__ import annotations

import math
from collections import Counter

import pytest
from ai_platform_gateway import ProviderUnavailable, set_gateway
from ai_platform_gateway.testing import FakeProvider, fake_gateway
from claims_onboarding.mapping import embed as embed_mod
from claims_onboarding.mapping.embed import GatewayEmbedder, embedder_kind
from claims_onboarding.mapping.pipeline import collect, decide
from claims_onboarding.mapping.retrieval import MemoryIndex
from claims_onboarding.privacy.classify import ColumnClass
from claims_onboarding.privacy.mask import free_text_mode, mask_table
from claims_onboarding.summary import deploy_profile, results_numbers
from claims_onboarding.synthetic.dictionary import DOCS_DIR, load_dictionary

NOTE = "Called Jordan Pike on 2026-10-12 about the claim; callback at 555-0145."


def test_free_text_is_masked_whole_in_the_light_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    cls = [ColumnClass(0, "Adjuster Notes", "FREE_TEXT", 0.9, "values")]
    monkeypatch.setenv("CLAIMS_FREE_TEXT", "mask")
    assert free_text_mode() == "mask"
    table = mask_table([[NOTE], [""]], cls, b"k" * 32, as_of_year=2026)
    masked = table.rows[0][0]
    assert masked != NOTE and len(masked) == len(NOTE) and "Jordan" not in masked
    assert table.rows[1] == [""] and table.counts == Counter({"FREE_TEXT": 1})
    assert "masked entirely" in cls[0].to_json()["reason"]
    monkeypatch.setenv("CLAIMS_FREE_TEXT", "scan")
    assert "scanned with Presidio" in cls[0].to_json()["reason"]
    monkeypatch.setenv("CLAIMS_FREE_TEXT", "sometimes")
    with pytest.raises(ValueError, match="CLAIMS_FREE_TEXT"):
        free_text_mode()


def test_gateway_embedder_returns_unit_vectors(monkeypatch: pytest.MonkeyPatch) -> None:
    gem = FakeProvider("gemini")
    set_gateway(fake_gateway({"gemini": gem}, environ={"GEMINI_API_KEY": "x"}))
    try:
        e = GatewayEmbedder()
        vectors = e.embed(["Date de naissance", "Montant"], "query")
        assert e.embed([], "query") == []
    finally:
        set_gateway(None)
    assert e.name == "gateway:gemini-embed-384" and len(vectors) == 2
    assert len(vectors[0]) == 384 and math.isclose(sum(x * x for x in vectors[0]), 1.0)
    assert gem.embed_requests[0].dimensions == 384
    monkeypatch.setenv("MAPPING_EMBEDDER", "gemini")
    assert embedder_kind() == "gemini"
    embed_mod._default.cache_clear()  # noqa: SLF001
    try:
        assert isinstance(embed_mod._default(), GatewayEmbedder)  # noqa: SLF001
    finally:
        embed_mod._default.cache_clear()  # noqa: SLF001
    monkeypatch.setenv("MAPPING_EMBEDDER", "openai")
    with pytest.raises(ValueError, match="MAPPING_EMBEDDER"):
        embedder_kind()


def test_retrieval_steps_aside_when_the_remote_embedder_fails() -> None:
    dictionary = load_dictionary()
    down = FakeProvider("gemini", embed_steps=[ProviderUnavailable("down", provider="gemini")])
    set_gateway(fake_gateway({"gemini": down}, environ={"GEMINI_API_KEY": "x"}))
    try:
        emb = GatewayEmbedder()
        index = MemoryIndex([])
        context = {"headers": ["Member ID", "Date of birth"],
                   "sample_rows": [["A1234567", "1961"]]}  # fmt: skip
        c = collect(context, dictionary, signals=("heuristics", "retrieval"), index=index,
                    embedder=emb)  # fmt: skip
    finally:
        set_gateway(None)
    assert c.retrieval_error == "AllProvidersFailed" and c.active == ["heuristics"]
    result = decide(c, "none")
    assert result.config.endswith("(retrieval unavailable)")


@pytest.mark.usefixtures("full_profile")
def test_light_profile_reports_its_own_mapping_results(monkeypatch: pytest.MonkeyPatch) -> None:
    assert deploy_profile() == "full"
    full = results_numbers(DOCS_DIR, "full")
    light = results_numbers(DOCS_DIR, "light")
    assert full["mapping"]["heldout_wrong_confident"] == 0
    assert light["mapping"]["heldout_wrong_confident"] == 0
    assert light["mapping"]["heldout_accuracy_on_suggested"] == 1.0
    assert light["rules_agreement"] == full["rules_agreement"]
    monkeypatch.setenv("DEPLOY_PROFILE", "light")
    assert deploy_profile() == "light"
    monkeypatch.setenv("DEPLOY_PROFILE", "tiny")
    with pytest.raises(ValueError, match="DEPLOY_PROFILE"):
        deploy_profile()
