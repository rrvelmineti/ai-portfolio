"""The committed results page matches what the engine produces."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from rewards_advisor.rules.report import RESULTS_PATH, render

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "rules_report.py"


def test_the_committed_results_page_is_current() -> None:
    assert RESULTS_PATH.read_text("utf-8") == render(), "run scripts/rules_report.py"


def test_the_page_states_what_it_proves() -> None:
    text = render()
    assert "**52 of 52 pass.**" in text
    assert "| verified | excerpt | 119 |" in text and "| unverified | excerpt | 12 |" in text
    assert "Apple Card" in text
    assert "closed to new applicants" in text  # Citi Custom Cash


def test_the_script_writes_and_checks(tmp_path: Path, monkeypatch: object, capsys: object) -> None:
    spec = importlib.util.spec_from_file_location("rules_report", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["rules_report"] = module
    spec.loader.exec_module(module)
    assert module.main(["--check"]) == 0
    fake = tmp_path / "r.md"
    fake.write_text("old")
    monkeypatch.setattr(module, "RESULTS_PATH", fake)  # type: ignore[attr-defined]
    assert module.main(["--check"]) == 1
    assert module.main([]) == 0 and fake.read_text("utf-8") == render()
