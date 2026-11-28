"""The held-out clients 11-13 are frozen: pinned hashes, checker passes, new header styles."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from claims_onboarding.synthetic.check import check_all
from claims_onboarding.synthetic.dictionary import HELDOUT_DIR, SYNTHETIC_DIR
from claims_onboarding.synthetic.generate import generate_heldout
from claims_onboarding.synthetic.profiles import CLIENTS, HELDOUT_CLIENTS

# Pinned when the held-out set was committed (before any Phase 5 mapping code). Changing
# a held-out file means re-freezing it on purpose: update this hash in its own commit.
FROZEN_MANIFEST_SHA256 = "8b901cdf92ab4e0b5273aefbbb37b480097b94acbf6c021b886296b72bd3152c"


def test_heldout_manifest_is_frozen() -> None:
    data = (HELDOUT_DIR / "manifest.json").read_bytes()
    assert hashlib.sha256(data).hexdigest() == FROZEN_MANIFEST_SHA256


def test_heldout_files_match_their_keys() -> None:
    assert check_all(HELDOUT_DIR) == []


def test_heldout_generation_is_deterministic(tmp_path: Path) -> None:
    generate_heldout(tmp_path)
    committed = sorted(p.relative_to(HELDOUT_DIR) for p in HELDOUT_DIR.rglob("*")
                       if p.is_file() and p.name != "README.md")  # fmt: skip
    assert committed and all((tmp_path / p).read_bytes() == (HELDOUT_DIR / p).read_bytes()
                             for p in committed)  # fmt: skip


def test_heldout_header_styles_are_unused_by_clients_1_to_10() -> None:
    seen = {h.casefold() for c in CLIENTS for h, _ in c.columns}
    seen |= {h.casefold() for c in CLIENTS for h in (c.week2_rename[1], c.week2_new_column[0])}
    heldout = {h.casefold() for c in HELDOUT_CLIENTS for h, _ in c.columns}
    assert not heldout & seen
    assert {c.number for c in HELDOUT_CLIENTS} == {11, 12, 13}
    manifest = json.loads((HELDOUT_DIR / "manifest.json").read_text("utf-8"))
    assert manifest["note"].startswith("HELD OUT") and len(manifest["files"]) == 6
    assert not (SYNTHETIC_DIR / "client_11_okb").exists()
