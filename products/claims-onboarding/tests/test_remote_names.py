"""The path and name rules behind watch folders: what an admin may configure and what a
remote server may call a file (ADR 0016). No network."""

from __future__ import annotations

import pytest
from claims_onboarding.ingestion import remote
from claims_onboarding.ingestion.remote import (
    UnsafePath,
    clean_bucket,
    clean_s3_prefix,
    clean_sftp_path,
    confined,
    free_name,
    is_safe_name,
    matches,
)


@pytest.mark.parametrize("bad", ["", "  ", "../etc", "a/../b", "a\\b", "x\ty", "x" * 501])
def test_sftp_folders_that_could_escape_or_are_odd_are_refused(bad: str) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - the message differs per case
        clean_sftp_path(bad)


def test_sftp_folders_are_normalised() -> None:
    assert clean_sftp_path("/upload//in/./") == "/upload/in"
    assert clean_sftp_path("drop") == "drop"


@pytest.mark.parametrize("bad", ["/abs/", "a\\b/", "a//b/", "a/./b/", "../x/", "a/../b/", "x\x01/"])
def test_s3_prefixes_that_could_escape_are_refused(bad: str) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        clean_s3_prefix(bad)


def test_s3_prefixes_end_in_one_slash_or_are_empty() -> None:
    assert clean_s3_prefix("incoming") == "incoming/"
    assert clean_s3_prefix("a/b/") == "a/b/"
    assert clean_s3_prefix("") == ""


@pytest.mark.parametrize(
    "bad", ["", "ab", "UPPER", "has_underscore", "a..b", "-start", "end-" * 20]
)
def test_bucket_names_are_checked(bad: str) -> None:
    with pytest.raises(ValueError, match="bucket"):
        clean_bucket(bad)
    assert clean_bucket(" claims-drop ") == "claims-drop"


@pytest.mark.parametrize(
    "name",
    [
        "",
        ".",
        "..",
        ".hidden.csv",
        "a/b.csv",
        "a\\b.csv",
        "tab\there.csv",
        "x" * 256,
        "bell\x07.csv",
    ],
)
def test_remote_names_we_will_not_touch(name: str) -> None:
    assert is_safe_name(name) is False


def test_ordinary_names_pass() -> None:
    assert is_safe_name("week 1 (final).csv") and is_safe_name("claims_2025-01.xlsx")


@pytest.mark.parametrize("part", ["", ".", "..", "a/b", "a\\b", "a\x00b"])
def test_confined_refuses_anything_but_one_plain_segment(part: str) -> None:
    for base in ("/inbox", "inbox", ""):
        with pytest.raises(UnsafePath):
            confined(base, remote.PROCESSED, part)


def test_confined_builds_paths_under_the_base() -> None:
    assert confined("/inbox", "processed", "a.csv") == "/inbox/processed/a.csv"
    assert confined("inbox/", "rejected", "a.csv") == "inbox/rejected/a.csv"
    assert confined("", "processed", "a.csv") == "processed/a.csv"  # login directory


def test_confined_refuses_a_base_that_normalises_outside_itself() -> None:
    with pytest.raises(UnsafePath):
        confined("/", "..", "x")


def test_a_name_collision_gets_a_suffix_not_an_overwrite() -> None:
    taken = {"week1.csv"}
    assert free_name("fresh.csv", "v1", lambda n: n in taken) == "fresh.csv"
    assert free_name("week1.csv", "etag/9", lambda n: n in taken) == "week1-etag9.csv"
    assert free_name("README", "v:2", lambda n: True) == "README-v2"
    assert free_name("a.csv", "!!!", lambda n: True) == "a-x.csv"  # nothing usable in the version


def test_file_patterns_are_case_insensitive_and_comma_separated() -> None:
    assert matches("Week1.CSV", "*.csv") and matches("a.txt", "*.csv, *.txt")
    assert not matches("a.xlsx", "*.csv,*.txt")
    assert matches("anything.bin", "")  # no pattern means everything
