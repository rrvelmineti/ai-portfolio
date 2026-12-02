"""Every card must say where its terms came from and when, and admit what it could not verify."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError
from rewards_advisor.rules import get_card, load_cards
from rewards_advisor.rules.catalog import cards_dir
from rewards_advisor.rules.models import Card, Evidence, Status
from rewards_advisor.rules.taxonomy import CATEGORIES

CARDS = load_cards()
TODAY = date(2026, 12, 2)


def test_there_are_25_cards_with_unique_ids_and_a_file_each() -> None:
    assert len(CARDS) == 25
    assert len({c.id for c in CARDS}) == 25
    assert sorted(p.stem for p in cards_dir().glob("*.json")) == [c.id for c in CARDS]


@pytest.mark.parametrize("card", CARDS, ids=[c.id for c in CARDS])
def test_every_card_records_its_public_source_and_the_date_checked(card: Card) -> None:
    assert str(card.source_url).startswith(("https://", "http://"))
    assert card.checked_on <= TODAY and card.checked_on >= date(2026, 11, 1)
    assert all(str(u).startswith(("https://", "http://")) for u in card.extra_sources)


@pytest.mark.parametrize("card", CARDS, ids=[c.id for c in CARDS])
def test_a_term_is_never_left_unmarked(card: Card) -> None:
    for status in (card.annual_fee.status, card.base.status, *(r.status for r in card.rules)):
        assert status in set(Status)
    if card.point_value is not None:
        assert card.point_value.checked_on <= TODAY
        assert card.point_value.cents == 1  # the conservative default, until a card says otherwise
        assert str(card.point_value.source_url).startswith("http")


@pytest.mark.parametrize("card", CARDS, ids=[c.id for c in CARDS])
def test_rates_and_categories_are_sane(card: Card) -> None:
    for rule in card.rules:
        assert all(c == "*" or c in CATEGORIES for c in rule.categories)
        assert (
            rule.rate > card.base.rate
            or rule.status is Status.UNVERIFIED
            or rule.rate >= card.base.rate
        )
        assert rule.rate <= (20 if card.reward_unit == "points" else 1)


def test_issuer_terms_are_verified_and_the_unverified_ones_are_named() -> None:
    unverified = {c.id: c.unverified_terms() for c in CARDS if c.unverified_terms()}
    assert set(unverified) == {
        "amex_platinum",
        "apple_card",
        "chase_freedom_flex",
        "citi_custom_cash",
        "discover_it_cash_back",
    }
    assert unverified["amex_platinum"] == ["flights_5x"]  # left for the owner's own check
    assert unverified["citi_custom_cash"] == ["portal_5pct"]
    assert unverified["chase_freedom_flex"] == ["rotating_2026q3", "rotating_2027q1"]
    assert set(unverified["discover_it_cash_back"]) == {
        "rotating_2026q1",
        "rotating_2026q2",
        "rotating_2026q3",
        "rotating_2027q1",
    }
    assert set(unverified["apple_card"]) == {
        "apple_3pct",
        "apple_pay_2pct",
        "annual_fee",
        "base_rate",
    }
    assert "UNVERIFIED" in get_card("apple_card").note


def test_the_known_facts_a_reader_would_check_first() -> None:
    assert get_card("citi_custom_cash").open_to_new_applicants is False
    assert get_card("amex_blue_cash_preferred").annual_fee.amount == 95
    assert get_card("chase_sapphire_reserve").annual_fee.amount == 795
    assert get_card("citi_double_cash").base.rate == Decimal("0.02")
    assert get_card("costco_anywhere_visa").membership_required == "costco"
    assert get_card("citi_strata_premier").point_value is not None
    assert get_card("citi_strata_premier").point_value.status is Status.VERIFIED  # type: ignore[union-attr]


def test_unknown_card_is_a_key_error() -> None:
    with pytest.raises(KeyError):
        get_card("nope")


def _valid() -> dict[str, object]:
    data: dict[str, object] = json.loads((cards_dir() / "citi_double_cash.json").read_text("utf-8"))
    return data


def test_the_schema_rejects_bad_files() -> None:
    bad = _valid() | {"surprise": 1}
    with pytest.raises(ValidationError):
        Card.model_validate(bad)
    with pytest.raises(ValidationError):  # a points card needs a point value
        Card.model_validate(_valid() | {"reward_unit": "points"})
    with pytest.raises(ValidationError):  # a rule on an unknown category
        Card.model_validate(
            _valid()
            | {
                "rules": [
                    {"id": "x", "categories": ["pizza"], "rate": "0.03", "status": "verified"}
                ]
            }
        )
    with pytest.raises(ValidationError):  # a cap and a group at once
        Card.model_validate(
            _valid()
            | {
                "cap_groups": {"g": {"amount": "10", "period": "year"}},
                "rules": [
                    {
                        "id": "x",
                        "categories": ["dining"],
                        "rate": "0.03",
                        "status": "verified",
                        "cap": {"amount": "10", "period": "year"},
                        "cap_group": "g",
                    }
                ],
            }  # fmt: skip
        )
    with pytest.raises(ValidationError):  # an undefined cap group
        Card.model_validate(
            _valid()
            | {
                "rules": [
                    {
                        "id": "x",
                        "categories": ["dining"],
                        "rate": "0.03",
                        "status": "verified",
                        "cap_group": "g",
                    }
                ]
            }
        )
    with pytest.raises(ValidationError):  # a malformed quarter
        Card.model_validate(
            _valid()
            | {
                "rules": [
                    {
                        "id": "x",
                        "categories": ["dining"],
                        "rate": "0.03",
                        "status": "verified",
                        "quarter": "Q4-2026",
                    }
                ]
            }
        )
    rule = {"id": "x", "categories": ["dining"], "rate": "0.03", "status": "verified"}
    with pytest.raises(ValidationError):  # duplicate rule ids
        Card.model_validate(_valid() | {"rules": [rule, rule]})


def test_a_duplicate_card_id_is_refused(tmp_path: Path) -> None:
    from rewards_advisor.rules.catalog import load_cards as loader

    text = (cards_dir() / "citi_double_cash.json").read_text("utf-8")
    (tmp_path / "a.json").write_text(text)
    (tmp_path / "b.json").write_text(text)
    loader.cache_clear()
    try:
        with pytest.raises(ValueError, match="duplicate"):
            loader(tmp_path)
    finally:
        loader.cache_clear()


@pytest.mark.parametrize("card", CARDS, ids=[c.id for c in CARDS])
def test_a_verified_term_has_a_full_page_or_a_second_issuer_source(card: Card) -> None:
    for name, term in card._terms():
        assert term.evidence in set(Evidence)
        if term.status is Status.VERIFIED:
            assert term.evidence is Evidence.PAGE or (
                term.corroborated_by is not None and term.corroborated_by != card.source_url
            ), (card.id, name)


def test_evidence_counts_are_what_the_results_page_reports() -> None:
    counts: dict[tuple[str, str], int] = {}
    for card in CARDS:
        for _, term in card._terms():
            key = (term.status.value, term.evidence.value)
            counts[key] = counts.get(key, 0) + 1
    assert sum(counts.values()) == 140
    assert counts.get(("verified", "page"), 0) == 0  # no full issuer page has been read yet
    assert counts[("verified", "excerpt")] == 119  # each with a second issuer source
    assert counts[("unverified", "excerpt")] == 12
    assert counts[("policy", "excerpt")] == 9


def test_a_closed_card_names_the_issuer_notice() -> None:
    closed = [c for c in CARDS if not c.open_to_new_applicants]
    assert [c.id for c in closed] == ["citi_custom_cash"]
    assert all(c.closed_source is not None for c in closed)
    with pytest.raises(ValidationError, match="closed_source"):
        Card.model_validate(_valid() | {"open_to_new_applicants": False})


def test_the_schema_refuses_an_uncorroborated_excerpt_marked_verified() -> None:
    data = _valid()
    data["annual_fee"] = {"amount": "0", "status": "verified", "evidence": "excerpt"}
    with pytest.raises(ValidationError, match="second issuer source"):
        Card.model_validate(data)
    data["annual_fee"] = {
        "amount": "0",
        "status": "verified",
        "evidence": "excerpt",
        "corroborated_by": data["source_url"],
    }  # the same page is not a second source
    with pytest.raises(ValidationError, match="second issuer source"):
        Card.model_validate(data)
    data["annual_fee"] = {"amount": "0", "status": "verified", "evidence": "page"}
    assert Card.model_validate(data).annual_fee.evidence is Evidence.PAGE
