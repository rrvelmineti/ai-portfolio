"""Intake safety checks, run on the raw bytes before anything parses them.

All failing checks are reported together (the analyst fixes everything in one go):

- **size:** at most ``CLAIMS_MAX_UPLOAD_BYTES`` (default 20 MB);
- **filename:** no path separators, ``..``, control characters or NUL; at most 255
  characters. Only the cleaned name is kept, for display; storage keys are random;
- **extension:** ``.csv``, ``.txt``, ``.tsv`` or ``.xlsx``;
- **content sniffing** (the extension isn't trusted): executables, PDFs and archives are
  refused by their magic bytes; a text extension needs text content; ``.xlsx`` needs a
  real workbook (a zip with ``[Content_Types].xml`` and ``xl/workbook.xml``);
- **zip-bomb guard** for ``.xlsx``, before openpyxl sees it: at most 200 entries, 100 MB
  uncompressed in total, and no entry compressed more than 100:1.
"""

from __future__ import annotations

import io
import os
import unicodedata
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass

from ai_platform_common.config import get_env

TEXT_EXTENSIONS = (".csv", ".txt", ".tsv")
XLSX_EXTENSION = ".xlsx"
# (magic prefix, what it is)
MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"MZ", "a Windows executable"),
    (b"\x7fELF", "a Linux executable"),
    (b"\xcf\xfa\xed\xfe", "a macOS executable"),
    (b"\xca\xfe\xba\xbe", "a macOS executable"),
    (b"%PDF", "a PDF"),
    (b"\x1f\x8b", "a gzip archive"),
    (b"Rar!", "a RAR archive"),
    (b"7z\xbc\xaf\x27\x1c", "a 7-Zip archive"),
    (b"PK\x03\x04", "a zip file"),
)


@dataclass(frozen=True)
class Limits:
    max_bytes: int = 20 * 1024 * 1024
    max_rows: int = 100_000
    xlsx_max_entries: int = 200
    xlsx_max_uncompressed: int = 100 * 1024 * 1024
    xlsx_max_ratio: int = 100

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Limits:
        raw = get_env("CLAIMS_MAX_UPLOAD_BYTES", environ)
        return cls(max_bytes=int(raw)) if raw else cls()


@dataclass(frozen=True)
class SafetyResult:
    filename: str  # cleaned, for display only
    kind: str | None  # "text" | "xlsx" | None when rejected
    reasons: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.reasons


def clean_filename(name: str) -> tuple[str, list[str]]:
    """``(display name, problems)``. Never used to build a path."""
    problems = []
    if not name or not name.strip():
        problems.append("the file has no name")
    if any(ch in name for ch in ("/", "\\")) or ".." in name.replace("\\", "/").split("/"):
        problems.append("the filename contains a path (/, \\ or ..)")
    if any(unicodedata.category(ch) == "Cc" for ch in name):
        problems.append("the filename contains control characters")
    if len(name) > 255:
        problems.append("the filename is longer than 255 characters")
    display = (
        "".join(
            ch
            for ch in os.path.basename(name.replace("\\", "/"))
            if unicodedata.category(ch) != "Cc"
        ).strip()
        or "(unnamed)"
    )
    return display[:255], problems


def sniff(data: bytes) -> tuple[str | None, str | None]:
    """``(kind, problem)`` from the content alone: kind is "xlsx" or "text"."""
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())
        except zipfile.BadZipFile:
            return None, "the file looks like a zip archive but is damaged"
        if {"[Content_Types].xml", "xl/workbook.xml"} <= names:
            return "xlsx", None
        return None, "the file is a zip archive, not an Excel workbook"
    for magic, what in MAGIC:
        if data.startswith(magic):
            return None, f"the content is {what}, not a claims extract"
    if b"\x00" in data:
        return None, "the content is binary (NUL bytes), not text"
    controls = sum(1 for b in data[:65536] if b < 0x20 and b not in (0x09, 0x0A, 0x0D))
    if controls > max(2, len(data[:65536]) // 1000):
        return None, "the content is binary (control characters), not text"
    return "text", None


def zip_bomb_problems(data: bytes, limits: Limits) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        entries = zf.infolist()
    problems = []
    if len(entries) > limits.xlsx_max_entries:
        problems.append(f"the workbook has {len(entries)} parts (limit {limits.xlsx_max_entries})")
    total = sum(e.file_size for e in entries)
    if total > limits.xlsx_max_uncompressed:
        problems.append(
            f"the workbook expands to {total // (1024 * 1024)} MB "
            f"(limit {limits.xlsx_max_uncompressed // (1024 * 1024)} MB)"
        )
    if any(e.file_size > limits.xlsx_max_ratio * max(e.compress_size, 1) for e in entries):
        problems.append(
            f"a workbook part is compressed more than {limits.xlsx_max_ratio}:1 (possible zip bomb)"
        )
    return problems


def check(filename: str, data: bytes, limits: Limits) -> SafetyResult:
    display, reasons = clean_filename(filename)
    if len(data) > limits.max_bytes:
        reasons.append(f"the file is {len(data):,} bytes (limit {limits.max_bytes:,})")
    if not data:
        reasons.append("the file is empty")
    extension = os.path.splitext(display)[1].lower()
    if extension not in (*TEXT_EXTENSIONS, XLSX_EXTENSION):
        reasons.append(
            f"'{extension or '(none)'}' files aren't accepted: use .csv, .txt, .tsv or .xlsx"
        )
    kind, problem = sniff(data) if data else (None, None)
    if problem:
        reasons.append(problem)
    elif kind == "xlsx" and extension in TEXT_EXTENSIONS:
        reasons.append(f"the content is an Excel workbook but the name ends in {extension}")
    elif kind == "text" and extension == XLSX_EXTENSION:
        reasons.append("the name ends in .xlsx but the content isn't an Excel workbook")
    if kind == "xlsx" and not problem:
        reasons.extend(zip_bomb_problems(data, limits))
    return SafetyResult(display, None if reasons else kind, tuple(reasons))
