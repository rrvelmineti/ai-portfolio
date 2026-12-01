"""The results registry: every headline number, defined once, with its source.

The README, the case study, the demo script and the metrics dashboard all take their numbers
from here, and a test fails when a document's results block differs from what this module
computes from the committed results docs. A number that isn't here doesn't go in a document.

Sources are repo-relative paths so a reader can open the doc the number came from.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from claims_onboarding.showcase.prices import estimate_usd, load_prices
from claims_onboarding.synthetic.dictionary import DOCS_DIR

PRODUCT_DOCS = "products/claims-onboarding/docs"
HEADLINE = "heuristics+retrieval+llm:gemini-35-flash-lite"
GEMINI = ("gemini", "gemini-3.5-flash-lite")
BEGIN, END = "<!-- results:begin -->", "<!-- results:end -->"
INLINE = re.compile(r"<!--r:([a-z0-9_]+)-->(.*?)<!--/r-->", re.S)


@dataclass(frozen=True)
class Result:
    key: str
    label: str
    value: str
    detail: str
    source: str  # repo-relative path of the doc the number comes from
    group: str  # mapping | privacy | rules | assistant | recurring | cost


def repo_root() -> Path:
    """The checkout root. Only meaningful from a source checkout: an installed package (the
    image) has no repo around it, and reads ``DOCS_DIR`` instead."""
    parents = Path(__file__).resolve().parents
    return parents[5] if len(parents) > 5 else Path("/")


def _pct(x: float) -> str:
    text = f"{x * 100:.1f}".rstrip("0").rstrip(".")
    return f"{text}%"


def person_recall_rows(markdown: str) -> dict[str, dict[str, float]]:
    """The "PII names (PERSON recall)" table of the profile comparison: per set (``dev``,
    ``heldout_v1``, ``heldout_v2``) the ``full`` and ``light`` recall, as fractions."""
    section = markdown.split("### PII names (PERSON recall)", 1)[1].split("\n###", 1)[0]
    keys = {"development": "dev", "held-out v1": "heldout_v1", "held-out v2": "heldout_v2"}
    out: dict[str, dict[str, float]] = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        name = next((k for t, k in keys.items() if cells[0].lower().startswith(t)), None)
        if name is None or len(cells) < 3:
            continue
        full, light = (float(c.rstrip("%")) / 100 for c in cells[1:3])
        out[name] = {"full": full, "light": light}
    return out


def independent_name_rows(text: str) -> dict[str, dict[str, Any]]:
    """Per spaCy model, the committed result on the independent public name set
    (``docs/independent-names-results.json``): recall, false-positive rate and counts."""
    parsed: dict[str, dict[str, Any]] = json.loads(text)["results"]
    return parsed


def find_doc(docs_dir: Path, name: str) -> Path:
    """A generated doc: shipped beside the results (the image), else the checkout's ``docs/``."""
    return next(
        (p for p in (docs_dir / name, repo_root() / "docs" / name) if p.is_file()),
        docs_dir / name,
    )


def _load(docs_dir: Path, name: str) -> Any:  # noqa: ANN401 - parsed JSON
    return json.loads((docs_dir / name).read_text("utf-8"))


def pii_recall_rows(markdown: str) -> dict[str, tuple[int, int]]:
    """Total ``(found, gold)`` per column of the guardrails "PII recall (found/gold)" table:
    ``dev`` and ``heldout_v2``. Parsed from the generated markdown, which has no JSON twin."""
    section = markdown.split("### PII recall (found/gold)", 1)[1].split("\n###", 1)[0]
    totals = {"dev": [0, 0], "heldout_v2": [0, 0]}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4 or not re.match(r"^[A-Z_]+$", cells[0]):
            continue
        for name, idx in (("dev", 1), ("heldout_v2", 3)):
            if m := re.match(r"(\d+)/(\d+)", cells[idx]):
                totals[name][0] += int(m.group(1))
                totals[name][1] += int(m.group(2))
    return {k: (v[0], v[1]) for k, v in totals.items()}


def build(root: Path | None = None, docs_dir: Path | None = None) -> list[Result]:
    """Every result, computed from the committed docs. ``docs_dir`` holds the product's
    results (``DOCS_DIR``: the checkout's, or the image's ``CLAIMS_DOCS_DIR``); the guardrails
    table is looked for there, then under ``root`` (the checkout)."""
    root = root or repo_root()
    docs_dir = docs_dir or (root / PRODUCT_DOCS if (root / PRODUCT_DOCS).is_dir() else DOCS_DIR)
    d = PRODUCT_DOCS  # where a reader finds each source in the repository
    mapping, light = _load(docs_dir, "mapping-results.json"), _load(
        docs_dir, "mapping-results-light.json")  # fmt: skip
    rules, assistant = (
        _load(docs_dir, "rules-results.json"),
        _load(docs_dir, "assistant-results.json"),
    )
    recurring = _load(docs_dir, "recurring-results.json")
    out: list[Result] = []

    held = mapping["configs"][HEADLINE]["heldout"]
    held_light = light["configs"][HEADLINE]["heldout"]
    out += [
        Result("mapping_accuracy", "Mapping accuracy on suggestions (held-out)",
               _pct(held["accuracy_on_suggested"]),
               f"{held['columns']} held-out columns; "
               f"{_pct(held['abstain_rate'])} left for a person",
               f"{d}/mapping-results.md", "mapping"),
        Result("mapping_wrong_confident", "Wrong and confident (held-out)",
               str(held["wrong_confident"]), f"of {held['columns']} held-out columns",
               f"{d}/mapping-results.md", "mapping"),
        Result("mapping_accuracy_light", "Mapping accuracy, hosted demo profile (held-out)",
               _pct(held_light["accuracy_on_suggested"]),
               f"{held_light['columns']} held-out columns; "
               f"{_pct(held_light['abstain_rate'])} left for a person",
               f"{d}/mapping-results-light.md", "mapping"),
    ]  # fmt: skip

    pn = mapping["privacy_numbers"]
    pii = sum(n["pii_columns"] for n in pn.values())
    leaked = sum(n["pii_columns_unmasked"] for n in pn.values())
    out.append(Result("pii_columns_unmasked", "PII columns left unmasked (column level)",
                      f"{leaked} of {pii}",
                      f"{pn['dev']['pii_columns']} development + {pn['heldout']['pii_columns']} "
                      "held-out columns, default-deny masking; a column-level measure, "
                      "not about names inside free text",
                      f"{d}/mapping-results.md", "privacy"))  # fmt: skip

    guardrails = next(
        (
            p
            for p in (docs_dir / "guardrails-results.md", root / "docs/guardrails-results.md")
            if p.is_file()
        ),
        docs_dir / "guardrails-results.md",
    )
    recall = pii_recall_rows(guardrails.read_text("utf-8")) if guardrails.is_file() else {}
    for key, label, name, note in (
        ("pii_recall_dev", "PII recall, development set", "dev",
         "the set the detectors were tuned on"),
        ("pii_recall_heldout", "PII recall, held-out set", "heldout_v2",
         "unseen text, much smaller"),
    ):  # fmt: skip
        if name not in recall:
            continue
        found, gold = recall[name]
        out.append(Result(key, label, f"{_pct(found / gold)} ({found}/{gold})",
                          f"all entity types combined; {note}", "docs/guardrails-results.md",
                          "privacy"))  # fmt: skip

    profiles = find_doc(docs_dir, "deploy-profiles.md")
    names = person_recall_rows(profiles.read_text("utf-8")) if profiles.is_file() else {}
    if "heldout_v2" in names:
        light = names["heldout_v2"]["light"]
        label = "Free-text names caught, light profile (our own held-out set)"
        out.append(Result("person_recall_light", label, f"{_pct(light)} (held-out v2)",
                          f"PERSON recall on unseen text with the 512 MB model; "
                          f"{_pct(names['dev']['light'])} on the development set; the full "
                          f"profile reaches {_pct(names['heldout_v2']['full'])}",
                          "docs/deploy-profiles.md", "privacy"))  # fmt: skip

    independent_json = find_doc(docs_dir, "independent-names-results.json")
    independent = (independent_name_rows(independent_json.read_text("utf-8"))
                   if independent_json.is_file() else {})  # fmt: skip
    for key, model, profile in (("names_independent_light", "en_core_web_sm", "light"),
                                ("names_independent_full", "en_core_web_lg", "full")):  # fmt: skip
        r = independent.get(model)
        if r is None:
            continue
        label = f"Free-text names fully masked, {profile} profile (independent set)"
        out.append(Result(key, label,
                          f"{_pct(r['recall'])} ({r['fully_masked']}/{r['names']})",
                          f"a public Apache-2.0 synthetic set not written by this project; a "
                          f"partly masked name is a miss; {_pct(r['false_positive_rate'])} of "
                          f"{r['clean_documents']} clean documents falsely flagged",
                          "docs/independent-names-results.md", "privacy"))  # fmt: skip

    ag = rules["agreement"]
    matched = ag["keyed_errors"] if not ag["disagreeing_files"] else None
    out.append(Result("rules_agreement", "Planted data errors found by the rules",
                      f"{matched} of {ag['keyed_errors']}" if matched is not None
                      else f"see doc ({ag['keyed_errors']} keyed)",
                      f"across {ag['files']} files; {len(ag['disagreeing_files'])} files disagree",
                      f"{d}/rules-results.md", "rules"))  # fmt: skip

    held_scores = assistant["scores"]["heldout"]
    for key, name, label in (("assistant_routing_gemini", "gemini-35-flash-lite", "Gemini"),
                             ("assistant_routing_groq", "groq-oss", "Groq")):  # fmt: skip
        s = held_scores[name]
        out.append(Result(key, f"Assistant routing, held-out ({label})", _pct(s["intent_accuracy"]),
                          f"{s['intent_correct']} of {s['intent_total']} questions routed "
                          "correctly",
                          f"{d}/assistant-results.md", "assistant"))  # fmt: skip
    shown = sum(s["shown_model_lines"] for s in held_scores.values())
    bad = sum(s["shown_unsupported"] + s["shown_invented"] for s in held_scores.values())
    rate = max(s["unsupported_number_rate"] for s in held_scores.values())
    out.append(Result("assistant_unsupported", "Unsupported or invented lines shown (held-out)",
                      str(bad), f"of {shown} model-worded lines; "
                      f"unsupported-number rate {_pct(rate)}",
                      f"{d}/assistant-results.md", "assistant"))  # fmt: skip

    rs = recurring["summary"]
    week2 = recurring["week2"]
    week2_detected = sum(bool(f["added_detected"]) + bool(f["rename_detected"]) for f in week2)
    detected = week2_detected + rs["frozen_detected"]
    planted_files = rs["frozen_planted"] + len(week2)  # week-2 files each have planted changes
    out += [
        Result("recurring_detected", "Planted changes detected in recurring files",
               f"{detected} of {rs['planted_changes']}",
               f"{week2_detected} in the week-2 files, {rs['frozen_detected']} in the frozen files",
               f"{d}/recurring-results.md", "recurring"),
        Result("recurring_false_accepts", "Files with a planted change that were auto-accepted",
               str(rs["false_auto_accepts"]), f"of {planted_files} files with planted changes",
               f"{d}/recurring-results.md", "recurring"),
        Result("recurring_clean_accepted", "Clean recurring files auto-accepted",
               f"{rs['clean_auto_accepted']} of {rs['clean_files']}",
               f"plus the near-limit file (rows x{rs['near_limit_ratio']}): "
               f"{rs['near_limit_auto_accepted']} of {rs['near_limit_files']}",
               f"{d}/recurring-results.md", "recurring"),
    ]  # fmt: skip

    # Estimated cost at paid rates: the mapping call's tokens per file (mapping-results) at
    # the committed price table, spread over the frozen recurring files' mean row count.
    as_of, table = load_prices(docs_dir)
    price = table[GEMINI]
    per_file = estimate_usd(price, held["input_tokens_per_file"], held["output_tokens_per_file"])
    rows = [f["rows"] for f in recurring["frozen"]]
    mean_rows = sum(rows) / len(rows)
    out += [
        Result("est_cost_per_file", "Estimated AI cost per file at paid rates",
               f"${per_file:.4f}",
               f"mapping suggestions only, {held['input_tokens_per_file']} input and "
               f"{held['output_tokens_per_file']} output tokens at Gemini 3.5 Flash-Lite list "
               f"price (as of {as_of}); an estimate, the demo pays nothing",
               f"{d}/prices.json", "cost"),
        Result("est_cost_per_1000_rows", "Estimated AI cost per 1,000 rows at paid rates",
               f"${per_file / mean_rows * 1000:.4f}",
               f"the same estimate spread over {mean_rows:.0f} rows, the mean of the frozen "
               "recurring files; an estimate",
               f"{d}/prices.json", "cost"),
    ]  # fmt: skip
    return out


def by_key(results: list[Result]) -> dict[str, Result]:
    return {r.key: r for r in results}


def table_markdown(results: list[Result]) -> str:
    """The results table every document embeds."""
    lines = ["| Measure | Result | Basis | Source |", "|---|---:|---|---|"]
    for r in results:
        lines.append(
            f"| {r.label} | **{r.value}** | {r.detail} "
            f"| [{Path(r.source).name}]({{root}}{r.source}) |"
        )
    return "\n".join(lines)


def render(text: str, results: list[Result], *, rel_root: str) -> str:
    """Fill the results block and the inline markers of one document.

    ``rel_root`` is the path from that document back to the repo root ("" for the README,
    "../" for ``docs/``) so the source links resolve."""
    values = {r.key: r.value for r in results}
    block = table_markdown(results).replace("{root}", rel_root)
    if BEGIN in text:
        head, rest = text.split(BEGIN, 1)
        _, tail = rest.split(END, 1)
        text = f"{head}{BEGIN}\n{block}\n{END}{tail}"
    return INLINE.sub(lambda m: f"<!--r:{m.group(1)}-->{values[m.group(1)]}<!--/r-->", text)


# document -> path from it back to the repo root
DOCUMENTS = {"README.md": "", "docs/case-study.md": "../", "docs/demo-script.md": "../"}


def stale_documents(root: Path | None = None, *, write: bool = False) -> list[str]:
    """Documents whose results block or inline numbers differ from the registry (fixed in
    place when ``write``). A document with neither a block nor a marker is itself an error:
    it was meant to carry numbers."""
    root = root or repo_root()
    results, stale = build(root), []
    for rel, back in DOCUMENTS.items():
        path = root / rel
        text = path.read_text("utf-8")
        if BEGIN not in text and not INLINE.search(text):
            stale.append(f"{rel} (no results block)")
            continue
        fresh = render(text, results, rel_root=back)
        if fresh != text:
            stale.append(rel)
            if write:
                path.write_text(fresh, "utf-8")
    return stale
