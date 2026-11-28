"""Format detection and parsing, with per-client overrides.

Detection, each step overridable (the analyst's overrides are saved on the client):

- **encoding:** a UTF-8 BOM -> UTF-8 (BOM); else strict UTF-8; else strict cp1252 (curly
  quotes, euro sign); else latin-1, reported as a fallback (it decodes anything). For a
  file with no bytes in 0x80-0x9F, cp1252 and latin-1 read identically; the report says so;
- **delimiter:** comma, pipe or tab, whichever gives the most rows with the same field
  count (more fields wins a tie);
- **header offset:** the first row with the body's field count and 2+ non-empty cells
  (title lines before it are skipped);
- **footer:** a last row starting ``TOTAL``, ``GRAND TOTAL`` or ``TRAILER``;
- **sheet (.xlsx):** the first sheet with data.

Rows keep their physical line number (or sheet row), so the intake report and every later
finding can point at the client's own line.
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any

from claims_onboarding.ingestion.safety import Limits

DELIMITERS = (",", "|", "\t")
ENCODINGS = ("utf-8", "utf-8-sig", "cp1252", "latin-1")
FOOTER = re.compile(r"(grand\s+)?totals?\b|trailer\b", re.IGNORECASE)
# a plain or currency-formatted number: never treated as a formula
NUMBER = re.compile(r"(?=.*[0-9])[+-]?\$?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)?(?:\.[0-9]+)?")
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


@dataclass(frozen=True)
class Overrides:
    encoding: str | None = None
    delimiter: str | None = None
    header_line: int | None = None  # 1-based physical line (sheet row for .xlsx)
    footer_lines: int | None = None  # 0 or 1
    sheet: str | None = None

    @classmethod
    def from_json(cls, raw: dict[str, Any] | None) -> Overrides:
        raw = raw or {}
        unknown = set(raw) - {"encoding", "delimiter", "header_line", "footer_lines", "sheet"}
        if unknown:
            raise ValueError(f"unknown override(s): {sorted(unknown)}")
        o = cls(**raw)
        if o.encoding is not None and o.encoding not in ENCODINGS:
            raise ValueError(f"encoding must be one of {', '.join(ENCODINGS)}")
        if o.delimiter is not None and o.delimiter not in DELIMITERS:
            raise ValueError("delimiter must be ',', '|' or a tab")
        if o.header_line is not None and o.header_line < 1:
            raise ValueError("header_line must be 1 or more")
        if o.footer_lines is not None and o.footer_lines not in (0, 1):
            raise ValueError("footer_lines must be 0 or 1")
        return o

    def to_json(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass
class Parsed:
    kind: str
    encoding: str | None = None
    encoding_note: str | None = None
    delimiter: str | None = None
    header_line: int = 1
    footer_lines: int = 0
    sheet: str | None = None
    sheets: list[str] = field(default_factory=list)
    headers: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    lines: list[int] = field(default_factory=list)  # physical line of each row
    blank_rows: list[int] = field(default_factory=list)  # 1-based row numbers
    footer: list[str] | None = None
    problems: list[str] = field(default_factory=list)

    def detected(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "encoding": self.encoding,
            "encoding_note": self.encoding_note,
            "delimiter": self.delimiter,
            "header_line": self.header_line,
            "footer_lines": self.footer_lines,
            "sheet": self.sheet,
            "sheets": self.sheets,
        }


class ParseFailed(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def decode(data: bytes, encoding: str | None = None) -> tuple[str, str, str | None]:
    """``(text, encoding, note)``."""
    if encoding is not None:
        try:
            return data.decode(encoding), encoding, "set by override"
        except UnicodeDecodeError:
            raise ParseFailed([f"the file isn't valid {encoding} (override)"]) from None
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig"), "utf-8-sig", "UTF-8 with a byte-order mark"
    for name in ("utf-8", "cp1252"):
        try:
            text = data.decode(name)
        except UnicodeDecodeError:
            continue
        note = None
        if name == "cp1252" and not any(0x80 <= b <= 0x9F for b in data):
            note = "reads identically as latin-1 (no bytes in 0x80-0x9F)"
        return text, name, note
    return data.decode("latin-1"), "latin-1", "fallback: not valid UTF-8 or cp1252"


def detect_delimiter(text: str) -> str:
    sample = text.splitlines()[:60]
    best: tuple[int, int, str] = (-1, -1, ",")
    for d in DELIMITERS:
        counts = [len(r) for r in csv.reader(sample, delimiter=d) if r]
        if not counts:
            continue
        width, freq = Counter(counts).most_common(1)[0]
        score = (freq if width > 1 else 0, width, d)
        if score[:2] > best[:2]:
            best = score
    return best[2]


def _split(records: list[tuple[int, list[str]]], overrides: Overrides, parsed: Parsed) -> None:
    """Find header and footer, then fill headers/rows/lines/blank_rows/footer."""
    while records and not any(c.strip() for c in records[-1][1]):
        records.pop()  # trailing empty lines
    widths = Counter(len(cells) for _, cells in records if len(cells) > 1)
    if not widths:
        raise ParseFailed(["no header row found (the file has no delimited rows)"])
    width = widths.most_common(1)[0][0]
    if overrides.header_line is not None:
        idx = next(
            (i for i, (line, _) in enumerate(records) if line == overrides.header_line), None
        )
        if idx is None:
            raise ParseFailed([f"line {overrides.header_line} isn't a row in this file (override)"])
    else:
        idx = next(
            (
                i
                for i, (_, cells) in enumerate(records)
                if len(cells) == width and sum(1 for c in cells if c.strip()) >= 2
            ),
            None,
        )
        if idx is None:  # pragma: no cover - the widest common row always qualifies
            raise ParseFailed(["no header row found"])
    parsed.header_line, headers = records[idx][0], records[idx][1]
    body = records[idx + 1 :]
    footer_lines = overrides.footer_lines
    if footer_lines is None:
        footer_lines = 1 if body and body[-1][1] and FOOTER.match(body[-1][1][0].strip()) else 0
    parsed.footer_lines = footer_lines
    if footer_lines:
        parsed.footer = body[-1][1]
        body = body[:-1]
    parsed.headers = [h.strip() for h in headers]
    bad = []
    for n, (line, cells) in enumerate(body, start=1):
        if not any(c.strip() for c in cells):
            parsed.blank_rows.append(n)
            cells = [""] * len(headers)
        elif len(cells) != len(headers):
            bad.append(line)
            continue
        parsed.rows.append(cells)
        parsed.lines.append(line)
    if bad:
        parsed.problems.append(
            f"{len(bad)} row(s) don't have {len(headers)} fields, e.g. line(s) "
            f"{', '.join(map(str, bad[:5]))}: check the delimiter or quoting"
        )


def parse_text(data: bytes, overrides: Overrides) -> Parsed:
    text, encoding, note = decode(data, overrides.encoding)
    delimiter = overrides.delimiter or detect_delimiter(text)
    parsed = Parsed("text", encoding=encoding, encoding_note=note, delimiter=delimiter)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    records: list[tuple[int, list[str]]] = []
    start = 1
    try:
        for cells in reader:
            records.append((start, cells))
            start = reader.line_num + 1
    except csv.Error as exc:
        raise ParseFailed(
            [f"the file can't be read as delimited text near line {start}: {exc}"]
        ) from None
    _split(records, overrides, parsed)
    return parsed


def parse_xlsx(data: bytes, overrides: Overrides) -> Parsed:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        sheets = list(wb.sheetnames)
        tables: dict[str, list[tuple[int, list[str]]]] = {}
        wanted = [overrides.sheet] if overrides.sheet else sheets
        if overrides.sheet and overrides.sheet not in sheets:
            raise ParseFailed([f"no sheet called {overrides.sheet!r} (override)"])
        for name in wanted:
            rows = []
            for i, values in enumerate(wb[name].iter_rows(values_only=True), start=1):
                # read-only rows come padded to the sheet's width (None -> "")
                rows.append((i, ["" if v is None else str(v) for v in values]))
            if any(sum(1 for v in c if v) > 1 for _, c in rows):
                tables[name] = rows
                break
    finally:
        wb.close()
    if not tables:
        raise ParseFailed(["the workbook has no sheet with data"])
    sheet, records = next(iter(tables.items()))
    parsed = Parsed("xlsx", sheet=sheet, sheets=sheets)
    _split(records, overrides, parsed)
    return parsed


def parse(data: bytes, kind: str, overrides: Overrides, limits: Limits) -> Parsed:
    """Parse ``data``; raises ``ParseFailed`` with every problem found."""
    parsed = parse_xlsx(data, overrides) if kind == "xlsx" else parse_text(data, overrides)
    problems = list(parsed.problems)
    if not parsed.rows:
        problems.append("the file has a header but no data rows")
    if len(parsed.rows) > limits.max_rows:
        problems.append(f"the file has {len(parsed.rows):,} rows (limit {limits.max_rows:,})")
    if blank := [i + 1 for i, h in enumerate(parsed.headers) if not h]:
        problems.append(f"blank header in column(s) {blank}")
    if dupes := sorted(h for h, n in Counter(parsed.headers).items() if n > 1 and h):
        problems.append(f"duplicate header(s): {dupes}")
    if problems:
        raise ParseFailed(problems)
    return parsed


def formula_cells(parsed: Parsed) -> list[dict[str, Any]]:
    """Cells a spreadsheet could run as a formula (``= + - @``, tab, CR), by position only.

    Plain and currency-formatted numbers (``-15.00``, ``+5``, ``-$12.50``) aren't flagged.
    """
    flagged = []
    for n, row in enumerate(parsed.rows, start=1):
        for header, value in zip(parsed.headers, row, strict=True):
            if value.startswith(FORMULA_START) and not NUMBER.fullmatch(value.rstrip() or "x"):
                flagged.append({"row": n, "line": parsed.lines[n - 1], "column": header})
    return flagged


def neutralise_for_export(value: str) -> str:
    """Make a cell safe for CSV/Excel export: a leading ``'`` stops formula evaluation."""
    if value.startswith(FORMULA_START) and not NUMBER.fullmatch(value.rstrip() or "x"):
        return "'" + value
    return value
