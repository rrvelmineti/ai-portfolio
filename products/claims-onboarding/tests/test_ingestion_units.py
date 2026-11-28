"""Ingestion building blocks without a database: parsing, safety checks, crypto, storage."""

from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pytest
from claims_onboarding.ingestion.crypto import FileKeys, HashKeys, KeyConfigError, canonical_row
from claims_onboarding.ingestion.parse import (
    Overrides,
    ParseFailed,
    decode,
    formula_cells,
    neutralise_for_export,
    parse,
)
from claims_onboarding.ingestion.safety import Limits, check, clean_filename
from claims_onboarding.ingestion.sources import UploadSource
from claims_onboarding.ingestion.storage import LocalStore, S3Store, store_from_env
from claims_onboarding.synthetic.dictionary import SYNTHETIC_DIR
from claims_onboarding.synthetic.formats import FileFormat, read, write
from claims_onboarding.synthetic.profiles import CLIENTS

MANIFEST: dict[str, Any] = json.loads((SYNTHETIC_DIR / "manifest.json").read_text("utf-8"))
LIMITS = Limits()


def _parse(data: bytes, name: str = "f.csv", overrides: Overrides | None = None) -> Any:
    safety = check(name, data, LIMITS)
    assert safety.ok, safety.reasons
    assert safety.kind is not None
    return parse(data, safety.kind, overrides or Overrides(), LIMITS)


# ---------------------------------------------------------------- the 20 synthetic files


@pytest.mark.parametrize("entry", MANIFEST["files"], ids=lambda e: f"{e['code']}-week{e['week']}")
def test_every_synthetic_file_parses_exactly_with_detection(entry: dict[str, Any]) -> None:
    data = (SYNTHETIC_DIR / entry["path"]).read_bytes()
    parsed = _parse(data, entry["path"].rsplit("/", 1)[1])
    client = next(c for c in CLIENTS if c.number == entry["client"])
    headers, rows = read(client.fmt, data)
    key = json.loads((SYNTHETIC_DIR / entry["mapping_key"]["path"]).read_text("utf-8"))
    assert parsed.headers == headers == [c["header"] for c in key["columns"]]
    assert parsed.rows == rows and len(parsed.rows) == entry["rows"]
    fmt = entry["format"]
    assert (parsed.kind, parsed.header_line, parsed.footer_lines) == (
        fmt["kind"] if fmt["kind"] == "xlsx" else "text",
        fmt["header_line"],
        fmt["footer_lines"],
    )
    if fmt["kind"] == "csv":
        assert parsed.delimiter == fmt["delimiter"]
        expected = {"utf-8": "utf-8-sig" if fmt["bom"] else "utf-8", "latin-1": "cp1252"}
        assert parsed.encoding == expected[fmt["encoding"]]  # latin-1 text reads as cp1252
    # every physical line number agrees with the error key's
    errors = json.loads((SYNTHETIC_DIR / entry["error_key"]["path"]).read_text("utf-8"))["errors"]
    assert all(parsed.lines[e["row"] - 1] == e["line"] for e in errors)


def test_latin1_file_reads_as_cp1252_and_the_report_says_identical() -> None:
    entry = next(e for e in MANIFEST["files"] if e["code"] == "SNS" and e["week"] == 1)
    parsed = _parse((SYNTHETIC_DIR / entry["path"]).read_bytes())
    assert parsed.encoding == "cp1252" and "identically as latin-1" in parsed.encoding_note
    assert "Número_Reclamo" in parsed.headers


# ---------------------------------------------------------------- encodings


def test_cp1252_curly_quotes_and_euro_sign() -> None:
    text = "Claim,Note,Amount\nC1,“paid in full” – thanks,€12.50\n"
    data = text.encode("cp1252")
    with pytest.raises(UnicodeDecodeError):
        data.decode("utf-8")  # so detection has to move past UTF-8
    parsed = _parse(data)
    assert parsed.encoding == "cp1252" and parsed.encoding_note is None  # 0x80-0x9F bytes used
    assert parsed.rows == [["C1", "“paid in full” – thanks", "€12.50"]]


def test_latin1_is_the_last_resort() -> None:
    data = "Claim,Code\nC1,X\x81Y\n".encode("latin-1")  # 0x81 is undefined in cp1252
    text, encoding, note = decode(data)
    assert (encoding, text.splitlines()[1]) == ("latin-1", "C1,X\x81Y")
    assert note is not None and note.startswith("fallback")


def test_utf8_and_bom_and_encoding_override() -> None:
    assert decode("a,b\n1,é\n".encode())[1] == "utf-8"
    assert decode(b"\xef\xbb\xbfa,b\n")[1:] == ("utf-8-sig", "UTF-8 with a byte-order mark")
    assert decode("a,é".encode(), "latin-1") == ("a,Ã©", "latin-1", "set by override")
    with pytest.raises(ParseFailed, match="isn't valid utf-8"):
        decode("é".encode("latin-1"), "utf-8")


# ---------------------------------------------------------------- layout detection and overrides


def test_title_lines_footer_and_overrides() -> None:
    data = b"Acme extract\nRun 2026-11-01\nClaim,Billed\nC1,10.00\nC2,5.50\nTOTAL,15.50\n"
    parsed = _parse(data)
    assert (parsed.header_line, parsed.footer_lines, parsed.footer) == (3, 1, ["TOTAL", "15.50"])
    assert parsed.lines == [4, 5]
    kept = _parse(data, overrides=Overrides(footer_lines=0))
    assert kept.rows[-1] == ["TOTAL", "15.50"]
    with pytest.raises(ParseFailed, match="line 9 isn't a row"):
        _parse(data, overrides=Overrides(header_line=9))
    forced = _parse(b"a;b|c\n1;2|3\n", overrides=Overrides(delimiter="|"))
    assert forced.headers == ["a;b", "c"]


def test_overrides_are_validated() -> None:
    assert Overrides.from_json({"delimiter": "\t", "footer_lines": 1}).to_json() == {
        "delimiter": "\t",
        "footer_lines": 1,
    }
    for bad, message in (
        ({"delimiter": ";"}, "delimiter"),
        ({"encoding": "utf-16"}, "encoding"),
        ({"header_line": 0}, "header_line"),
        ({"footer_lines": 2}, "footer"),
        ({"colour": "red"}, "unknown"),
    ):
        with pytest.raises(ValueError, match=message):
            Overrides.from_json(bad)


def test_parse_problems_are_reported_together() -> None:
    with pytest.raises(ParseFailed) as info:
        _parse(b"a,b,a\n1,2,3\n4,5\n")
    joined = " ".join(info.value.problems)
    assert "1 row(s) don't have 3 fields" in joined and "duplicate header(s): ['a']" in joined
    with pytest.raises(ParseFailed, match="no data rows"):
        _parse(b"a,b\n\n\n")
    with pytest.raises(ParseFailed, match="blank header"):
        _parse(b"a,,c\n1,2,3\n")
    with pytest.raises(ParseFailed, match="no header row"):
        _parse(b"just one column\nand another line\n")
    with pytest.raises(ParseFailed, match="rows"):
        parse(b"a,b\n1,2\n3,4\n", "text", Overrides(), Limits(max_rows=1))


def test_blank_rows_are_kept_and_flagged() -> None:
    parsed = _parse(b"a,b\n1,2\n,\n3,4\n")
    assert parsed.blank_rows == [2] and parsed.rows[1] == ["", ""] and len(parsed.rows) == 3


def test_xlsx_sheet_detection_and_override() -> None:
    from openpyxl import Workbook

    wb = Workbook()
    assert wb.active is not None
    wb.active.title = "Notes"
    wb.active.append(["only one cell"])
    data_sheet = wb.create_sheet("Claims")
    for row in (["Claim", "Paid"], ["C1", "1.00"]):
        data_sheet.append(row)
    raw = io.BytesIO()
    wb.save(raw)
    parsed = _parse(raw.getvalue(), "w.xlsx")
    assert (parsed.sheet, parsed.sheets, parsed.rows) == (
        "Claims",
        ["Notes", "Claims"],
        [["C1", "1.00"]],
    )
    with pytest.raises(ParseFailed, match="no sheet called 'Nope'"):
        _parse(raw.getvalue(), "w.xlsx", Overrides(sheet="Nope"))


# ---------------------------------------------------------------- formula injection


def test_formula_like_cells_are_flagged_but_plain_numbers_are_not() -> None:
    data = (
        b'Claim,Amount,Note\nC1,-15.00,=HYPERLINK("x")\nC2,+5,@SUM(A1)\n'
        b'C3,"-$1,234.50",-cmd\nC4,"\t1",+\n'
    )
    parsed = _parse(data)
    flagged = {(f["row"], f["column"]) for f in formula_cells(parsed)}
    assert flagged == {(1, "Note"), (2, "Note"), (3, "Note"), (4, "Amount"), (4, "Note")}
    assert neutralise_for_export("=1+1") == "'=1+1" and neutralise_for_export("-15.00") == "-15.00"
    assert neutralise_for_export("@x") == "'@x" and neutralise_for_export("plain") == "plain"


# ---------------------------------------------------------------- safety checks


def _xlsx(entries: dict[str, bytes]) -> bytes:
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, body in entries.items():
            zf.writestr(name, body)
    return raw.getvalue()


WORKBOOK = {"[Content_Types].xml": b"<Types/>", "xl/workbook.xml": b"<workbook/>"}


def test_safety_rejects_oversized_files() -> None:
    result = check("big.csv", b"a,b\n" + b"1,2\n" * 300, Limits(max_bytes=1000))
    assert not result.ok and "limit 1,000" in result.reasons[0]


def test_safety_rejects_a_renamed_executable() -> None:
    for magic, what in (
        (b"MZ\x90\x00", "Windows executable"),
        (b"\x7fELF\x02", "Linux"),
        (b"%PDF-1.7", "PDF"),
        (b"\x1f\x8b\x08", "gzip"),
    ):
        result = check("claims.csv", magic + b"\x00" * 64, LIMITS)
        assert not result.ok and any(what in r for r in result.reasons), result.reasons


def test_safety_rejects_bad_extensions_and_mismatched_content() -> None:
    assert "'.exe' files aren't accepted" in check("x.exe", b"a,b\n1,2\n", LIMITS).reasons[0]
    assert any("(none)" in r for r in check("noext", b"a,b\n", LIMITS).reasons)
    real_xlsx = (SYNTHETIC_DIR / "client_04_srh" / "week1.xlsx").read_bytes()
    assert any(
        "Excel workbook but the name ends in .csv" in r
        for r in check("claims.csv", real_xlsx, LIMITS).reasons
    )
    assert any(
        "isn't an Excel workbook" in r for r in check("c.xlsx", b"a,b\n1,2\n", LIMITS).reasons
    )
    assert any(
        "zip archive, not an Excel" in r
        for r in check("c.xlsx", _xlsx({"a.txt": b"x"}), LIMITS).reasons
    )
    assert any("damaged" in r for r in check("c.xlsx", b"PK\x03\x04garbage", LIMITS).reasons)
    assert any(
        "binary" in r for r in check("c.csv", b"a,b\n" + b"\x01\x02\x03" * 50, LIMITS).reasons
    )
    assert check("c.csv", b"", LIMITS).reasons == ("the file is empty",)


def test_safety_rejects_path_traversal_and_control_characters_in_names() -> None:
    for name in (
        "../../etc/passwd.csv",
        "..\\windows\\claims.csv",
        "a/b.csv",
        "evil\x00.csv",
        "tab\tname.csv",
        "",
        "x" * 300 + ".csv",
    ):
        display, problems = clean_filename(name)
        assert problems, name
        assert "/" not in display and "\\" not in display and "\x00" not in display
    assert clean_filename("Claims Jan 2026.csv") == ("Claims Jan 2026.csv", [])


def test_safety_rejects_zip_bombs() -> None:
    ratio_bomb = _xlsx({**WORKBOOK, "xl/worksheets/sheet1.xml": b"0" * 2_000_000})
    reasons = check("bomb.xlsx", ratio_bomb, LIMITS).reasons
    assert any("compressed more than 100:1" in r for r in reasons)
    many = _xlsx({**WORKBOOK, **{f"xl/part{i}.xml": b"x" for i in range(250)}})
    assert any("parts (limit 200)" in r for r in check("many.xlsx", many, LIMITS).reasons)
    big = _xlsx({**WORKBOOK, "xl/big.xml": bytes(range(256)) * 4_000})
    assert any(
        "expands to" in r
        for r in check(
            "big.xlsx", big, Limits(xlsx_max_uncompressed=10_000, xlsx_max_ratio=10**6)
        ).reasons
    )


def test_limits_from_env() -> None:
    assert Limits.from_env({}).max_bytes == 20 * 1024 * 1024
    assert Limits.from_env({"CLAIMS_MAX_UPLOAD_BYTES": "1234"}).max_bytes == 1234


# ---------------------------------------------------------------- crypto


def test_envelope_round_trip_rotation_and_wrong_key() -> None:
    old = FileKeys.from_env({"CLAIMS_FILE_KEYS": "old-secret-" + "o" * 30})
    data_key, wrapped = old.new_data_key()
    token = data_key.encrypt(b"raw file bytes")
    assert b"raw file bytes" not in token and b"raw file bytes" not in wrapped
    rotated = FileKeys.from_env(
        {"CLAIMS_FILE_KEYS": "new-secret-" + "n" * 30 + ",old-secret-" + "o" * 30}
    )
    assert rotated.unwrap(wrapped).decrypt(token) == b"raw file bytes"
    row = data_key.encrypt_row(["Ana Ruiz", "1970-01-01"])
    assert rotated.unwrap(wrapped).decrypt_row(row) == ["Ana Ruiz", "1970-01-01"]
    stranger = FileKeys.from_env({"CLAIMS_FILE_KEYS": "other-secret-" + "x" * 30})
    with pytest.raises(KeyConfigError, match="can't be unwrapped"):
        stranger.unwrap(wrapped)
    from cryptography.fernet import Fernet

    native = Fernet.generate_key().decode()
    assert (
        FileKeys.from_env({"CLAIMS_FILE_KEYS": native}).unwrap(
            FileKeys.from_env({"CLAIMS_FILE_KEYS": native}).new_data_key()[1]
        )
        is not None
    )


def test_key_configuration_errors_name_the_variable_not_the_value() -> None:
    with pytest.raises(KeyConfigError, match="CLAIMS_FILE_KEYS is not set"):
        FileKeys.from_env({})
    with pytest.raises(KeyConfigError, match="32\\+ characters") as info:
        FileKeys.from_env({"CLAIMS_FILE_KEYS": "short-secret"})
    assert "short-secret" not in str(info.value)
    with pytest.raises(KeyConfigError, match="at least 32"):
        HashKeys.from_env({"CLAIMS_HASH_KEYS": "too-short"})


def test_row_hashes_are_per_tenant_hmacs_not_plain_sha256() -> None:
    keys = HashKeys.from_env({"CLAIMS_HASH_KEYS": "hash-secret-" + "h" * 30})
    cells = ["CLM0001", "M12345678", "1970-01-01"]
    t1, t2 = uuid.uuid4(), uuid.uuid4()
    h = keys.current.row(t1, cells)
    assert h != hashlib.sha256(canonical_row(cells)).hexdigest()
    assert h != keys.current.row(t2, cells)  # another tenant, another hash
    assert h == keys.current.row(t1, list(cells))  # stable
    rotated = HashKeys.from_env(
        {"CLAIMS_HASH_KEYS": "next-secret-" + "n" * 30 + ",hash-secret-" + "h" * 30}
    )
    assert rotated.all()[1].row(t1, cells) == h and rotated.current.row(t1, cells) != h
    assert rotated.all()[1].key_id == keys.current.key_id != rotated.current.key_id


# ---------------------------------------------------------------- storage and sources


def test_local_store_and_key_validation(tmp_path: Path) -> None:
    store = LocalStore(tmp_path)
    key = f"{uuid.uuid4()}/{uuid.uuid4()}.bin"
    store.put(key, b"ciphertext")
    assert store.get(key) == b"ciphertext"
    store.delete(key)
    store.delete(key)  # idempotent
    assert not (tmp_path / key).exists()
    for bad in ("../escape.bin", "a/b.csv", f"{uuid.uuid4()}/../../x.bin"):
        with pytest.raises(ValueError, match="invalid object key"):
            store.put(bad, b"x")


def test_s3_store_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    import boto3
    from botocore.response import StreamingBody
    from botocore.stub import Stubber

    client = boto3.client(
        "s3", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test"
    )  # noqa: S106 - stubbed, never sent
    store = S3Store("claims-raw", client)
    key = f"{uuid.uuid4()}/{uuid.uuid4()}.bin"
    with Stubber(client) as stub:
        stub.add_response(
            "put_object",
            {},
            {
                "Bucket": "claims-raw",
                "Key": key,
                "Body": b"c",
                "ContentType": "application/octet-stream",
            },
        )
        stub.add_response(
            "get_object",
            {"Body": StreamingBody(io.BytesIO(b"c"), 1)},
            {"Bucket": "claims-raw", "Key": key},
        )
        stub.add_response("delete_object", {}, {"Bucket": "claims-raw", "Key": key})
        store.put(key, b"c")
        assert store.get(key) == b"c"
        store.delete(key)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    assert isinstance(store_from_env({"CLAIMS_STORAGE": "s3", "CLAIMS_S3_BUCKET": "b"}), S3Store)
    assert isinstance(store_from_env({}), LocalStore)
    with pytest.raises(ValueError, match="CLAIMS_S3_BUCKET"):
        store_from_env({"CLAIMS_STORAGE": "s3"})
    with pytest.raises(ValueError, match="'local' or 's3'"):
        store_from_env({"CLAIMS_STORAGE": "ftp"})


def test_upload_source() -> None:
    user = uuid.uuid4()
    (incoming,) = UploadSource("a.csv", b"x", user).fetch()
    assert (incoming.filename, incoming.data, incoming.source, incoming.received_by) == (
        "a.csv",
        b"x",
        "upload",
        user,
    )


def test_round_trip_with_the_generator_formats() -> None:
    """Belt and braces: the parser reads what the generator writes, for odd layouts."""
    rows = [["1", "é"], ["2", ""]]
    for fmt in (
        FileFormat(delimiter="|"),
        FileFormat(encoding="latin-1"),
        FileFormat(bom=True, preamble=("T",), footer_total=True),
    ):
        footer = ["TOTAL", "3"] if fmt.footer_total else None
        parsed = _parse(write(fmt, ["n", "v"], rows, footer))
        assert (parsed.headers, parsed.rows) == (["n", "v"], rows)
