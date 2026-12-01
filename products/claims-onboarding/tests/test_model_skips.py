"""A skipped model call is never silent (QA, ADR 0025): the run records whether the model was
called and, if not, why (cap reached, cache hit, profile off, provider down), the Exceptions
data carries it with the manual path, and the settings of a deployment never change what the
suite exercises."""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from ai_platform_demo.usage import DemoLimitReached
from ai_platform_gateway import GatewayError
from claims_onboarding.mapping import llm as llm_module
from claims_onboarding.mapping import service as mapping
from claims_onboarding.recurring import evalworld as ew
from claims_onboarding.recurring import service as rs
from claims_onboarding.synthetic.dictionary import load_dictionary
from sqlalchemy.orm import Session

from .conftest import Org, ingestion
from .test_mapping import ENTRIES, _client, _fakes, _key_model, _masked_file  # noqa: F401
from .test_recurring_flow import check_of, feed, rename_npi, variant, world  # noqa: F401


def _root_conftest() -> Any:  # noqa: ANN401 - the repo-root conftest, loaded from its path
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / "conftest.py"
    spec = importlib.util.spec_from_file_location("repo_root_conftest", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


__all__ = ["_fakes", "feed", "ingestion", "world"]


def test_a_called_model_is_recorded_as_called(
    session: Session,
    org_a: Org,
    ingestion: Any,  # noqa: ANN401
) -> None:
    entry = ENTRIES[(1, 1)]
    file = _masked_file(session, org_a, ingestion, _client(session, org_a), entry)
    gw, _ = _key_model(entry)
    run = mapping.run(session, org_a.scope, org_a.analyst, file.id, gateway=gw)
    note = run.result["model_call"]
    assert note["called"] is True and note["reason"] is None


def test_provider_down_is_recorded_with_its_reason(
    session: Session,
    org_a: Org,
    ingestion: Any,  # noqa: ANN401
) -> None:
    class Down:
        def complete(self, *_a: Any, **_k: Any) -> Any:  # noqa: ANN401
            raise GatewayError("no providers configured")

    file = _masked_file(session, org_a, ingestion, _client(session, org_a), ENTRIES[(4, 1)])
    run = mapping.run(session, org_a.scope, org_a.analyst, file.id, gateway=Down())
    note = run.result["model_call"]
    assert note["called"] is False and note["reason"] == "provider_down"
    assert "could not be reached" in note["meaning"] and "no providers" in note["detail"]


def test_a_run_without_the_model_says_profile_off(
    session: Session,
    org_a: Org,
    ingestion: Any,  # noqa: ANN401
) -> None:
    file = _masked_file(session, org_a, ingestion, _client(session, org_a), ENTRIES[(2, 1)])
    run = mapping.run(session, org_a.scope, org_a.analyst, file.id, signals=["heuristics"])
    note = run.result["model_call"]
    assert note["called"] is False and note["reason"] == "profile_off"


def test_a_reused_answer_is_a_cache_hit_and_makes_no_call() -> None:
    context = {"headers": ["Claim Id", "Amount"], "sample_rows": [["9{5}", "9.9{2}"]]}
    store: dict[str, dict[str, Any]] = {}

    class Dict:
        def get(self, key: str) -> dict[str, Any] | None:
            return store.get(key)

        def put(self, key: str, value: dict[str, Any]) -> None:
            store[key] = value

    class Gateway:
        calls = 0

        def complete(self, *_a: Any, **_k: Any) -> Any:  # noqa: ANN401
            Gateway.calls += 1
            raise GatewayError("only the first call may be made")

    first = llm_module.LlmResult(alias="a", cache_key="k", model="m")
    first_json = first.to_json()
    dictionary = load_dictionary()
    system, payload = llm_module.build_prompt(context, dictionary, [])
    store[llm_module.cache_key(system, payload, "a")] = first_json
    hit = llm_module.suggest(context, dictionary, alias="a", gateway=Gateway(), cache=Dict())
    assert Gateway.calls == 0 and hit.cached and hit.skipped == "cache_hit"
    note = llm_module.model_call_note(hit, ["heuristics", "retrieval", "llm"])
    assert note["called"] is False and note["reason"] == "cache_hit"


def test_the_header_screen_failing_is_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_headers: list[str]) -> list[int]:
        raise RuntimeError("classifier missing")

    monkeypatch.setattr(llm_module, "screen_headers", boom)
    context = {"headers": ["Claim Id"], "sample_rows": [["9{5}"]]}
    out = llm_module.suggest(context, load_dictionary(), alias="a")
    assert out.skipped == "screen_failed" and "unavailable" in (out.error or "")


def test_every_reason_has_words_for_the_screen() -> None:
    assert set(llm_module.SKIP_REASONS) == {
        "cap_reached", "cache_hit", "profile_off", "provider_down", "screen_failed"}  # fmt: skip
    for why in llm_module.SKIP_REASONS:
        note = llm_module.model_call_note(None, ["llm"], reason=why)
        assert note["called"] is False and note["meaning"]


# ----------------------------------------------- the recurring (Exceptions) path


def test_a_cap_during_a_recurring_file_is_a_reason_with_when_it_resets(
    world: ew.World,
    feed: Any,  # noqa: ANN401
) -> None:
    resets = datetime.now(UTC) + timedelta(hours=3)

    class Capped:
        def complete(self, *_a: Any, **_k: Any) -> Any:  # noqa: ANN401
            raise DemoLimitReached("global_daily", resets)

        def embed(self, *_a: Any, **_k: Any) -> Any:  # noqa: ANN401
            raise DemoLimitReached("global_daily", resets)

    world.gateway = Capped()  # type: ignore[assignment]  # the world installs it on ingest
    file = world.ingest(feed, *variant(rename_npi))
    check = check_of(world, file)
    (reason,) = [r for r in check.reasons if r["kind"] == "suggestions_unavailable"]
    assert reason["detail"]["why"] == "cap_reached"
    assert reason["detail"]["resets_at"] == resets.isoformat()
    assert "Demo limit reached" in reason["detail"]["message"]
    steps = rs.with_steps(check.reasons)
    assert any("Mapping screen" in s["next_step"] for s in steps)  # the manual path


def test_the_exceptions_data_says_the_model_was_not_called_and_why(
    world: ew.World,
    feed: Any,  # noqa: ANN401
) -> None:
    world.ingest(feed, *variant(rename_npi))  # the recording gateway is never available
    items = rs.exceptions(world.s, world.scope)
    item = next(i for i in items if i["client_id"] == feed.id)
    note = item["model_call"]
    assert note["called"] is False and note["reason"] == "provider_down"
    assert note["meaning"] and item["reasons"]  # the screen can show why, beside the reasons


def test_the_mapping_run_logs_the_decision_and_the_fallback_reason(
    session: Session,
    org_a: Org,
    ingestion: Any,
    caplog: pytest.LogCaptureFixture,  # noqa: ANN401
) -> None:
    file = _masked_file(session, org_a, ingestion, _client(session, org_a), ENTRIES[(2, 1)])
    with caplog.at_level(logging.INFO, logger="claims_onboarding.mapping.service"):
        mapping.run(session, org_a.scope, org_a.analyst, file.id, signals=["heuristics"])
    (record,) = [r for r in caplog.records if r.getMessage() == "mapping.model_call"]
    fields = record.fields  # type: ignore[attr-defined]
    assert fields["fallback_reason"] == "profile_off" and fields["called"] is False
    assert fields["changed_columns"] > 0 and fields["provider_decision"]["alias"]


# ----------------------------------------------- the suite does not inherit deployment settings


def test_deployment_settings_never_reach_a_test() -> None:
    root = _root_conftest()
    deployment_settings_in, DEPLOYMENT_SETTING_NAMES = (  # noqa: N806
        root.deployment_settings_in, root.DEPLOYMENT_SETTING_NAMES)  # fmt: skip
    assert deployment_settings_in(os.environ) == []
    assert deployment_settings_in(
        {
            "MAPPING_EMBEDDER": "gemini",
            "DEMO_AI_CAPS": "true",
            "DEPLOY_PROFILE": "light",
            "HOME": "/x",
        }
    ) == ["DEMO_AI_CAPS", "MAPPING_EMBEDDER"]  # the profile variables are kept on purpose
    assert {"MAPPING_EMBEDDER", "DEMO_AI_CAPS", "GUARD_LLM_CLASSIFIER"} <= DEPLOYMENT_SETTING_NAMES


def test_a_leaked_embedder_setting_degrades_retrieval_not_the_model_call(
    world: ew.World,
    feed: Any,
    monkeypatch: pytest.MonkeyPatch,  # noqa: ANN401
) -> None:
    """The QA failure: with MAPPING_EMBEDDER=gemini in the environment the recording gateway
    had no ``embed`` and retrieval crashed before the model call (zero calls). Now it behaves
    like an outage and the model is still asked about the renamed column."""
    from claims_onboarding.mapping.embed import set_embedder
    from claims_onboarding.recurring.evaluate import headers_sent

    set_embedder(None)  # no pinned embedder: the environment decides
    monkeypatch.setenv("MAPPING_EMBEDDER", "gemini")
    world.ingest(feed, *variant(rename_npi))
    assert headers_sent(world.gateway.prompts[-1:]) == ["Rendering NPI"]
