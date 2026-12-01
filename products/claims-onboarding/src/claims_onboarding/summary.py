"""The home screen's numbers (``GET /summary``): one live count from the database and the
headline results read from the committed evaluation docs (``docs/*-results.json``), so the
screen shows exactly what the results docs say and nothing is recomputed on request."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from ai_platform_auth import TenantScope
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from claims_onboarding.models import ClaimsFile, FileStatus
from claims_onboarding.showcase.results import (
    find_doc,
    independent_name_rows,
    person_recall_rows,
)
from claims_onboarding.synthetic.dictionary import DOCS_DIR

# the configuration the home screen reports (the demo's primary model; ADR 0014)
HEADLINE_CONFIG = "heuristics+retrieval+llm:gemini-35-flash-lite"


def deploy_profile() -> str:
    """``DEPLOY_PROFILE``: ``full`` (default) or ``light`` (the 512 MB host, ADR 0008)."""
    profile = (os.environ.get("DEPLOY_PROFILE") or "full").strip().lower()
    if profile not in ("full", "light"):
        raise ValueError("DEPLOY_PROFILE must be 'full' or 'light'")
    return profile


def _names(docs_dir: Path, profile: str) -> dict[str, Any] | None:
    """The free-text name measure for the live profile. The headline is the *independent* set
    (a public Apache-2.0 sample, not written by this project); our own held-out figure is kept
    for the Metrics screen."""
    own = docs_dir if docs_dir != DOCS_DIR else None

    def doc(name: str) -> Path:
        return find_doc(docs_dir, name) if own is None else docs_dir / name

    names: dict[str, Any] = {}
    profiles = doc("deploy-profiles.md")
    if profiles.is_file():
        try:
            rows = person_recall_rows(profiles.read_text("utf-8"))
        except (IndexError, ValueError):  # a doc without the table: say nothing, not wrong
            rows = {}
        if "heldout_v2" in rows:
            names["heldout"] = {"set": "held-out v2", "recall": rows["heldout_v2"][profile]}
    indep = doc("independent-names-results.json")
    if indep.is_file():
        model = "en_core_web_sm" if profile == "light" else "en_core_web_lg"
        r = independent_name_rows(indep.read_text("utf-8")).get(model)
        if r is not None:
            names["independent"] = {
                "recall": r["recall"], "false_positive_rate": r["false_positive_rate"],
                "names": r["names"], "clean_documents": r["clean_documents"], "model": model,
            }  # fmt: skip
    return names or None


@lru_cache(maxsize=4)
def results_numbers(docs_dir: Path = DOCS_DIR, profile: str = "full") -> dict[str, Any]:
    """Headline numbers from the committed results; ``None`` where a doc is missing. The
    light profile reports its own mapping results (Gemini embeddings), never the full one's."""
    out: dict[str, Any] = {"mapping": None, "rules_agreement": None, "privacy": None}
    mapping_name = "mapping-results-light.json" if profile == "light" else "mapping-results.json"
    mapping_path, rules_path = docs_dir / mapping_name, docs_dir / "rules-results.json"
    if mapping_path.is_file():
        report = json.loads(mapping_path.read_text("utf-8"))
        heldout = report["configs"][HEADLINE_CONFIG]["heldout"]
        out["mapping"] = {
            "config": HEADLINE_CONFIG,
            "heldout_columns": heldout["columns"],
            "heldout_accuracy_on_suggested": heldout["accuracy_on_suggested"],
            "heldout_wrong_confident": heldout["wrong_confident"],
            "heldout_abstain_rate": heldout.get("abstain_rate"),  # left for a person
        }
        if numbers := report.get("privacy_numbers"):
            out["privacy"] = {
                "pii_columns": sum(n["pii_columns"] for n in numbers.values()),
                "pii_columns_unmasked": sum(n["pii_columns_unmasked"] for n in numbers.values()),
            }
    out["names"] = _names(docs_dir, profile)
    if rules_path.is_file():
        agreement = json.loads(rules_path.read_text("utf-8"))["agreement"]
        keyed = int(agreement["keyed_errors"])
        out["rules_agreement"] = {
            "files": agreement["files"],
            "keyed_errors": keyed,
            "matched": keyed if not agreement["disagreeing_files"] else None,
        }
    return out


def summary(session: Session, scope: TenantScope) -> dict[str, Any]:
    """Files processed in this tenant (past ``received``) plus the committed results."""
    processed = session.scalar(
        scope.apply(select(func.count()).select_from(ClaimsFile), ClaimsFile).where(
            ClaimsFile.status != FileStatus.RECEIVED)
    )  # fmt: skip
    profile = deploy_profile()
    return {"files_processed": int(processed or 0), "profile": profile,
            # the deployed commit when the host says (Render), so a deploy can be verified
            "commit": os.environ.get("RENDER_GIT_COMMIT") or None,
            **results_numbers(DOCS_DIR, profile)}  # fmt: skip
