"""Privacy building blocks without a database: classification, surrogates, Safe Harbor
dates and ZIP codes, the values-free report, and the accuracy over the synthetic files."""

from __future__ import annotations

import json
import re
import uuid

import pytest
from ai_platform_guardrails.pii.recognizers import luhn_valid
from claims_onboarding.privacy.classify import ALL_TYPES, ColumnClass, classify_columns
from claims_onboarding.privacy.evaluate import evaluate
from claims_onboarding.privacy.mask import mask_table, privacy_report, surrogate_key
from claims_onboarding.privacy.surrogate import (
    LABELS,
    Surrogates,
    birth_year_only,
    year_only,
    zip3,
)

KEY = surrogate_key(b"t" * 32, uuid.UUID(int=1))
OTHER_FILE = surrogate_key(b"t" * 32, uuid.UUID(int=2))
TYPE_NAMES = tuple(t for t in ALL_TYPES if t != "NONE")


def _classes(*types: str) -> list[ColumnClass]:
    return [ColumnClass(i, f"c{i}", t, 1.0, "correction") for i, t in enumerate(types)]


def _shape(value: str) -> str:
    return re.sub(r"[a-z]", "a", re.sub(r"[A-Z]", "A", re.sub(r"[0-9]", "9", value)))


# ---------------------------------------------------------------- surrogates


@pytest.mark.parametrize(
    "value", ["MBR-004417-A", "W123456789", "Ana Ruiz", "CLM2026000123", "42 Elm St, Apt 3"]
)
def test_surrogates_keep_the_shape_and_differ_from_the_original(value: str) -> None:
    s = Surrogates(KEY).value("plain", value)
    assert s != value and len(s) == len(value) and _shape(s) == _shape(value)


def test_surrogates_are_consistent_within_a_file_and_differ_across_files() -> None:
    one, again, other = Surrogates(KEY), Surrogates(KEY), Surrogates(OTHER_FILE)
    assert (
        one.value("plain", "MBR-1") == one.value("plain", "MBR-1") == again.value("plain", "MBR-1")
    )
    assert one.value("plain", "MBR-1") != other.value("plain", "MBR-1")
    assert one.value("plain", "MBR-1") != one.value("plain", "MBR-2")  # no collisions


def test_npi_and_card_surrogates_stay_valid() -> None:
    s = Surrogates(KEY)
    npi = s.value("npi", "1234567893")  # a valid NPI (Luhn over 80840 + NPI)
    assert npi != "1234567893" and npi[0] == "1" and luhn_valid("80840" + npi)
    card = s.value("card", "4111111111111111")
    assert card != "4111111111111111" and len(card) == 16 and luhn_valid(card)


def test_no_surrogate_spells_a_type_name() -> None:
    s = Surrogates(KEY)
    words = [f"{w}{i}" for i in range(400) for w in ("abcde", "Zipper", "ddoob")]
    for w in words:
        assert not any(label in s.value("plain", w).casefold() for label in LABELS)


def test_punctuation_only_values_are_left_alone() -> None:
    assert Surrogates(KEY).value("plain", "--/--") == "--/--"


# ---------------------------------------------------------------- dates and ZIP codes


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("03/14/2024", "##/##/2024"),
        ("2024-03-14", "2024-##-##"),
        ("14-03-2024", "##-##-2024"),
        ("2024/03/14", "2024/##/##"),
        ("Mar 14, 2024", "### ##, 2024"),
        ("0314", "####"),
    ],
)
def test_dates_keep_their_shape_and_only_the_year(value: str, expected: str) -> None:
    assert year_only(value) == expected


def test_dates_of_birth_90_or_older_become_90_plus() -> None:
    assert birth_year_only("01/02/1930", 2026) == "90+"
    assert birth_year_only("01/02/1937", 2026) == "##/##/1937"  # 89: the year is allowed


def test_zip_codes_keep_three_digits_and_restricted_areas_become_000() -> None:
    assert zip3("12345") == "123##" and zip3("12345-6789") == "123##-####"
    assert zip3("03601") == "000##"  # 036: fewer than 20,000 people
    assert zip3("12") == "##"


# ---------------------------------------------------------------- masking a table


def test_mask_table_masks_by_column_type_and_counts() -> None:
    rows = [["Ana Ruiz", "1980-05-01", "12345", "10.00", ""],
            ["Ana Ruiz", "1931-01-01", "03601", "11.00", "x"]]  # fmt: skip
    table = mask_table(rows, _classes("PERSON", "DATE_OF_BIRTH", "ZIP_CODE", "NONE", "MEMBER_ID"),
                       KEY, as_of_year=2026)  # fmt: skip
    first, second = table.rows
    assert first[0] == second[0] != "Ana Ruiz"
    assert (first[1], second[1]) == ("1980-##-##", "90+")
    assert (first[2], second[2]) == ("123##", "000##")
    assert (first[3], first[4]) == ("10.00", "")  # NONE and blank cells are kept
    assert table.counts == {"PERSON": 2, "DATE_OF_BIRTH": 2, "ZIP_CODE": 2, "MEMBER_ID": 1}


@pytest.mark.usefixtures("full_profile")
def test_free_text_is_scanned_with_presidio() -> None:
    note = "Member Ana Ruiz called on 03/14/2024 from 555-201-3344 about her claim"
    table = mask_table([[note]], _classes("FREE_TEXT"), KEY, as_of_year=2026)
    masked = table.rows[0][0]
    assert "Ana Ruiz" not in masked and "555-201-3344" not in masked and "03/14" not in masked
    assert "2024" in masked and masked.startswith("Member ")
    assert any(k.startswith("FREE_TEXT:") for k in table.counts)


def test_masked_values_never_contain_a_type_name() -> None:
    rows = [[f"V{i:05d}", f"Name {i}", f"N{i}"] for i in range(300)]
    table = mask_table(rows, _classes("MEMBER_ID", "PERSON", "IDENTIFIER"), KEY, as_of_year=2026)
    for row in table.rows:
        for cell in row:
            assert not any(t.casefold() in cell.casefold() for t in TYPE_NAMES)
            assert "<" not in cell and ">" not in cell


def test_privacy_report_has_no_values() -> None:
    rows = [["Ana Ruiz", "M0001", "2024-03-14", "10.00"]]
    headers = ["Member Name", "Member ID", "Service Date", "Billed"]
    classes = classify_columns(headers, rows)
    table = mask_table(rows, classes, KEY, as_of_year=2026)
    report = privacy_report(classes, table, rows=1, hash_key_id="k1", as_of_year=2026)
    dumped = json.dumps(report)
    for value in [*rows[0], *table.rows[0]]:
        assert value not in dumped
    assert {c["header"]: c["type"] for c in report["columns"]} == {
        "Member Name": "PERSON", "Member ID": "MEMBER_ID", "Service Date": "DATE", "Billed": "NONE",
    }  # fmt: skip
    assert report["unmasked_columns"] == [
        {"header": "Billed", "reason": report["columns"][3]["reason"]}
    ]
    assert all(
        {"type", "confidence", "method", "masked", "reason"} <= set(c) for c in report["columns"]
    )


# ---------------------------------------------------------------- classification


def test_corrections_win_and_values_back_up_headers() -> None:
    headers = ["Prov", "When", "Notes", "Code"]
    rows = [["1234567893", "2024-03-14", "Patient called about a denied claim last week", "A1"]] * 4
    classes = {c.header: c for c in classify_columns(headers, rows, {"Code": "IDENTIFIER"})}
    assert (classes["Prov"].type, classes["Prov"].method) == ("NPI", "values")
    assert classes["When"].type == "DATE" and classes["Notes"].type == "FREE_TEXT"
    assert (classes["Code"].type, classes["Code"].method, classes["Code"].confidence) == (
        "IDENTIFIER", "correction", 1.0)  # fmt: skip


def test_a_date_header_without_date_values_is_not_masked_as_a_date() -> None:
    (cls,) = classify_columns(["Update Date Flag"], [["Y"], ["N"]] * 30)
    assert (cls.type, cls.method) == ("NONE", "values: a small closed set of words")
    (tiny,) = classify_columns(["Update Date Flag"], [["Y"], ["N"]])
    assert tiny.type == "UNCLASSIFIED"  # two rows prove nothing: masked by default


def test_accuracy_over_the_synthetic_files() -> None:
    """The CI target: every PII column of the 20 synthetic files is found (in-sample)."""
    result = evaluate()
    assert result["files"] == 20 and result["pii_columns"] > 100
    assert result["recall"] == 1.0 and result["precision"] >= 0.95, result["mistakes"]


# ---------------------------------------------------------------- default-deny (Phase 5)


@pytest.mark.parametrize(
    ("values", "kind"),
    [
        (["10.00", "$1,234.50", "-3.10"] * 20, "amounts"),
        (["E11.9", "I10", "J45.909"] * 20, "ICD-10 codes"),
        (["Z0123", "Z4567", "Z8901"] * 20, "procedure codes"),
        (["0101", "0450", "0981"] * 20, "revenue codes"),
        (["1", "2", "11", "110"] * 20, "small integers (counts or codes)"),
        (["paid", "denied", "pending", "in review"] * 20, "a small closed set of words"),
        ([], "empty"),
    ],
)
def test_positively_safe_columns(values: list[str], kind: str) -> None:
    from claims_onboarding.privacy.classify import safe_kind

    assert safe_kind(values) == kind


@pytest.mark.parametrize(
    "values",
    [
        ["M00012345", "M00012346"] * 30,  # repeated member ids: digits
        ["Ana Ruiz", "Bo Li"] * 30,  # one or two patients: names are several words
        ["G573", "G101", "G222"] * 30,  # group numbers
        ["CO-45", "PR-1"] * 40,  # coded but with digits: masked unnecessarily, by design
        ["paid", "denied"],  # too few rows to prove a closed set
        [f"SB{n:09d}" for n in range(200)],  # unique identifiers
        ["E11.9", "I10"] * 30 + [f"X{n}" for n in range(200)],  # mostly not codes
    ],
)
def test_everything_else_is_masked_by_default(values: list[str]) -> None:
    from claims_onboarding.privacy.classify import safe_kind

    assert safe_kind(values) is None
    rows = [[v] for v in values] or [[""]]
    (cls,) = classify_columns(["Mystery"], rows)
    assert (cls.type, cls.masked) == ("UNCLASSIFIED", True)
    assert cls.to_json()["reason"].startswith("masked by default (unclassified)")


def test_unclassified_columns_get_format_preserving_surrogates() -> None:
    rows = [[f"SB{n:09d}", "paid"] for n in range(60)]
    classes = classify_columns(["Mystery", "Outcome"], rows)
    assert [c.type for c in classes] == ["UNCLASSIFIED", "NONE"]
    table = mask_table(rows, classes, KEY, as_of_year=2026)
    first = table.rows[0]
    assert first[0] != rows[0][0] and _shape(first[0]) == _shape(rows[0][0])
    assert first[1] == "paid" and table.counts["UNCLASSIFIED"] == 60


def test_corrections_can_still_unmask_and_the_phase4_policy_is_available() -> None:
    rows = [["CO-45"], ["PR-1"]] * 40
    assert classify_columns(["Adj"], rows)[0].type == "UNCLASSIFIED"
    assert classify_columns(["Adj"], rows, {"Adj": "NONE"})[0].type == "NONE"
    assert classify_columns(["Adj"], rows, default_deny=False)[0].type == "NONE"


def test_misread_dates_of_birth_still_get_the_90_plus_rule() -> None:
    table = mask_table([["01/02/1930"]], _classes("DATE"), KEY, as_of_year=2026)
    assert table.rows[0][0] == "90+"


def test_no_pii_column_is_left_unmasked_on_clients_1_to_13() -> None:
    """The default-deny target, development and held out."""
    from claims_onboarding.synthetic.dictionary import HELDOUT_DIR

    for root in (None, HELDOUT_DIR):
        result = evaluate() if root is None else evaluate(root)
        assert result["pii_columns_unmasked"] == 0, result["unmasked_pii"]
        assert result["non_pii_masked_by_default"] <= 5, result["default_masked"]
