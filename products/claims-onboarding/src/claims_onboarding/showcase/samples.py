"""Sample files a visitor can download and upload on the hosted demo (synthetic only).

A fixed allowlist: the route takes a name from this table, never a path. Each sample belongs
to one step of the demo story, so a visitor who can't bring a file of their own can still
walk it (ADR 0021)."""

from __future__ import annotations

from dataclasses import dataclass

from claims_onboarding.demo_story import _entry, corrected_file
from claims_onboarding.synthetic.dictionary import HELDOUT_DIR, SYNTHETIC_DIR
from claims_onboarding.synthetic.profiles import CLIENTS, HELDOUT_CLIENTS
from claims_onboarding.synthetic.recurring import RECURRING_DIR

BWB = next(c for c in CLIENTS if c.code == "BWB")
CVH = next(c for c in CLIENTS if c.code == "CVH")
OKB = next(c for c in HELDOUT_CLIENTS if c.code == "OKB")


@dataclass(frozen=True)
class Sample:
    name: str  # what a visitor sees and the route's key
    label: str
    client_code: str
    client_name: str  # to create it on Clients if it isn't there
    step: str  # where in the demo story it belongs


SAMPLES: tuple[Sample, ...] = (
    Sample("okb-week1", "A new client's first file", OKB.code, OKB.name,
           "Create the client on Clients, upload this, then Mapping with AI suggestions."),
    Sample("cvh-week1-corrected", "Cedar Valley Health, corrected resubmission", CVH.code,
           CVH.name, "Upload to Cedar Valley Health after its issue letter, then compare "
           "with the first file on Rules."),
    Sample("bwb-week5", "Bluewater Benefits, next weekly file", BWB.code, BWB.name,
           "A recurring file with rows up 1.8x and nothing else: the checks accept it alone."),
)  # fmt: skip


def read_sample(name: str) -> tuple[Sample, bytes, str] | None:
    """``(sample, bytes, download filename)`` for an allowlisted name, else ``None``."""
    sample = next((s for s in SAMPLES if s.name == name), None)
    if sample is None:
        return None
    if sample.name == "okb-week1":
        entry = _entry(HELDOUT_DIR, OKB.number)
        path = HELDOUT_DIR / entry["path"]
        return sample, path.read_bytes(), f"okb-{path.name}"
    if sample.name == "cvh-week1-corrected":
        entry = _entry(SYNTHETIC_DIR, CVH.number)
        filename, data = corrected_file(CVH, entry)
        return sample, data, f"cvh-{filename}"
    path = RECURRING_DIR / BWB.slug / f"week5{BWB.fmt.extension}"
    return sample, path.read_bytes(), f"bwb-{path.name}"
