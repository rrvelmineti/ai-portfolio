"""The wallet API: assumptions in every response, bounded inputs, errors as 422."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from rewards_advisor.app import create_app
from rewards_advisor.settings import RewardsSettings
from rewards_advisor.wallet import ASSUMPTIONS

SAMPLE = Path(__file__).resolve().parents[1] / "eval" / "wallet_sample_request.json"


def client() -> TestClient:
    return TestClient(create_app(settings=RewardsSettings(database_url=None, app_env="dev")))


def test_the_sample_request_returns_the_engine_numbers_and_the_assumptions() -> None:
    body = client().post("/v1/wallet", json=json.loads(SAMPLE.read_text("utf-8"))).json()
    assert body["net_usd"] == "737.00" and body["baseline_usd"] == "454.00"
    assert body["assumptions"] == list(ASSUMPTIONS)
    assert "even across the year" in body["assumptions"][0]
    assert {c["card_id"] for c in body["cards"]} == {
        "amex_blue_cash_preferred",
        "citi_custom_cash",
        "citi_double_cash",
    }


def test_the_curve_endpoint_gives_each_wallet_size() -> None:
    sample = json.loads(SAMPLE.read_text("utf-8"))
    sample["allowed_cards"] = [
        "amex_blue_cash_everyday",
        "amex_blue_cash_preferred",
        "bofa_customized_cash",
        "capone_savor",
        "chase_freedom_unlimited",
        "citi_custom_cash",
        "citi_double_cash",
        "wf_active_cash",
    ]
    points = client().post("/v1/wallet/curve?up_to=4", json=sample).json()
    assert [p["result"]["net_usd"] for p in points] == ["483.00", "634.00", "737.00", "761.00"]
    assert points[0]["gain_from_previous_usd"] == "29.00"  # 483 vs the 454 baseline
    assert all("even across the year" in p["result"]["assumptions"][0] for p in points)


def test_bad_input_is_refused() -> None:
    c = client()
    assert c.post("/v1/wallet", json={"spend": []}).status_code == 422
    assert (
        c.post("/v1/wallet", json={"spend": [{"category": "crypto", "annual": "5"}]}).status_code
        == 422
    )
    assert (
        c.post("/v1/wallet", json={"spend": [{"category": "other", "annual": "-1"}]}).status_code
        == 422
    )
    assert (
        c.post(
            "/v1/wallet", json={"spend": [{"category": "other", "annual": "5"}], "max_cards": 9}
        ).status_code
        == 422
    )
    too_many = {"spend": [{"category": "other", "annual": "5"}] * 41}
    assert c.post("/v1/wallet", json=too_many).status_code == 422
    unknown = {"spend": [{"category": "other", "annual": "5"}], "allowed_cards": ["nope"]}
    r = c.post("/v1/wallet", json=unknown)
    assert r.status_code == 422 and "unknown cards" in r.json()["detail"]
    assert (
        c.post(
            "/v1/wallet/curve?up_to=9", json={"spend": [{"category": "other", "annual": "5"}]}
        ).status_code
        == 422
    )
    r = c.post("/v1/wallet/curve", json=unknown)
    assert r.status_code == 422
    assert (
        c.post(
            "/v1/wallet", json={"spend": [{"category": "other", "annual": "5"}], "extra": 1}
        ).status_code
        == 422
    )
