"""The showcase: the results registry, the documents that embed it, prices and metrics."""

from __future__ import annotations

import re
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from claims_onboarding.app import create_app
from claims_onboarding.showcase import results as registry
from claims_onboarding.showcase.prices import Price, estimate_usd, load_prices
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, PASSWORD, Org


def test_registry_numbers_come_from_the_committed_docs() -> None:
    got = registry.by_key(registry.build())
    assert got["mapping_wrong_confident"].value == "0"
    assert got["pii_columns_unmasked"].value.startswith("0 of ")
    assert got["recurring_detected"].value == "24 of 24"
    assert got["rules_agreement"].value.split(" of ")[0] == got["rules_agreement"].value.split(
        " of ")[1].split()[0]  # fmt: skip
    for r in got.values():  # every number points at a committed doc
        assert (registry.repo_root() / r.source).is_file(), r.source


def test_guardrails_recall_parser_sums_the_table() -> None:
    md = ("### PII recall (found/gold) and false positives\n\n| Entity | Dev | H1 | H2 | P | T |\n"
          "|---|---|---|---|---|---|\n| PERSON | 9/10 (90%) | 1/1 | 2/4 (50%) | x | 95% |\n"
          "| EMAIL | 5/5 (100%), 1 false pos. | 1/1 | 1/1 | x | 100% |\n\n### next\n")  # fmt: skip
    assert registry.pii_recall_rows(md) == {"dev": (14, 15), "heldout_v2": (3, 5)}


def test_person_recall_parser_and_the_name_measure_sit_beside_the_column_one() -> None:
    md = ("### PII names (PERSON recall)\n\n| Set | Full (`lg`) | Light (`sm`) |\n|---|---:|---:|\n"
          "| Development (gates CI; target 95%) | 97.8% | 95.6% |\n"
          "| Held-out v2 | 78.9% | 73.7% |\n\n- note\n")  # fmt: skip
    assert registry.person_recall_rows(md) == {
        "dev": {"full": 0.978, "light": 0.956},
        "heldout_v2": {"full": 0.789, "light": 0.737},
    }
    got = registry.by_key(registry.build())
    assert "column level" in got["pii_columns_unmasked"].label
    assert got["person_recall_light"].value == "73.7% (held-out v2)"
    assert got["person_recall_light"].source == "docs/deploy-profiles.md"  # our own held-out set
    light = got["names_independent_light"]  # the most independent number we have
    assert light.value.startswith("70.8%") and "Apache-2.0" in light.detail
    assert light.source == "docs/independent-names-results.md"
    assert got["names_independent_full"].value.startswith("84% (458")


def test_documents_match_the_registry() -> None:
    """The README, case study and demo script carry exactly the registry's numbers."""
    assert registry.stale_documents() == []


def test_render_fills_block_and_inline_markers() -> None:
    results = registry.build()
    text = f"x <!--r:est_cost_per_file-->old<!--/r--> y\n{registry.BEGIN}\nold\n{registry.END}\n"
    out = registry.render(text, results, rel_root="../")
    assert f"<!--r:est_cost_per_file-->{registry.by_key(results)['est_cost_per_file'].value}" in out
    assert "(../products/claims-onboarding/docs/mapping-results.md)" in out
    assert registry.render(out, results, rel_root="../") == out  # idempotent


def test_every_document_number_is_in_the_registry() -> None:
    """Inline markers can only name registry keys, so a stray number can't hide in one."""
    keys = {r.key for r in registry.build()}
    for rel in registry.DOCUMENTS:
        text = (registry.repo_root() / rel).read_text("utf-8")
        assert {m.group(1) for m in registry.INLINE.finditer(text)} <= keys, rel


def test_price_table_is_sourced_and_estimates_are_arithmetic() -> None:
    as_of, table = load_prices()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of)
    for price in table.values():
        assert price.source.startswith("https://") and price.input_per_1m > 0
    p = Price("x", "y", 0.30, 2.50, "https://example.test")
    assert estimate_usd(p, 1_000_000, 1_000_000) == pytest.approx(2.80)
    assert estimate_usd(p, 1830, 602) == pytest.approx(0.002054)


@pytest.fixture
def http(
    ingestion: Any,  # noqa: ANN401
    session_factory: sessionmaker[Session],
    session: Session,
    org_a: Org,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    session.commit()
    with TestClient(create_app(session_factory, ingestion=ingestion)) as c:
        yield c


def test_metrics_endpoint_is_viewer_visible_and_counts_only(http: TestClient, org_a: Org) -> None:
    r = http.post("/auth/login", data={"username": f"{org_a.tenant.slug}/{org_a.viewer.username}",
                                       "password": PASSWORD})  # fmt: skip
    body = http.get("/stats", headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    assert body.status_code == 200, body.text
    live = body.json()["live"]
    assert live["files"]["processed"] == 0 and live["recurring"]["auto_accept_rate"] is None
    assert live["ai"]["estimated_per_file_usd"] is None  # nothing processed: no average
    assert body.json()["evaluation"]
    assert http.get("/stats").status_code == 401
    assert http.get("/ui/metrics").status_code == 200


def _workflow(name: str) -> dict[Any, Any]:
    import yaml

    return dict(
        yaml.safe_load((registry.repo_root() / ".github/workflows" / name).read_text("utf-8"))
    )


def test_digest_workflow_ships_disabled_and_holds_no_secret() -> None:
    wf = _workflow("recurring-digest.yml")
    job = wf["jobs"]["digest"]
    assert job["if"] == "vars.DIGEST_ENABLED == 'true'"
    triggers = wf.get("on") or wf[True]  # YAML 1.1 reads a bare `on` as True
    assert "schedule" in triggers and "workflow_dispatch" in triggers  # YAML reads `on:` as True
    text = (registry.repo_root() / ".github/workflows/recurring-digest.yml").read_text("utf-8")
    assert "secrets.SLACK_WEBHOOK_URL" in text and "hooks.slack.com/services" not in text


def test_deploy_rebuilds_the_story_and_walks_it() -> None:
    text = (registry.repo_root() / ".github/workflows/deploy.yml").read_text("utf-8")
    assert "seed_walkthrough.py --reset" in text and "recurring backfill" in text
    assert "smoke_story.py" in text
    full = (registry.repo_root() / ".github/workflows/smoke-story.yml").read_text("utf-8")
    assert "--full" in full and "if: always()" in full  # the demo is put back whatever happened


def test_manager_guest_is_public_but_the_admin_is_not() -> None:
    from ai_platform_demo.landing import GUESTS

    names = {g.username for g in GUESTS}
    assert "demo-manager" in names and "demo-admin" not in names


def test_relative_links_in_the_showcase_documents_resolve() -> None:
    """README, case study, demo script and the kit link only to files that exist."""
    root = registry.repo_root()
    docs = [root / rel for rel in registry.DOCUMENTS] + sorted(
        (root / "docs/implementation-kit").glob("*.md")
    )
    link = re.compile(r"\]\((?!https?:|#|mailto:)([^)\s#]+)")
    missing = []
    for doc in docs:
        for target in link.findall(doc.read_text("utf-8")):
            if not (doc.parent / target).resolve().exists():
                missing.append(f"{doc.relative_to(root)} -> {target}")
    assert missing == []
    assert len(list((root / "docs/implementation-kit").glob("0*.md"))) == 9


def test_registry_works_from_only_what_the_image_ships(tmp_path: Path) -> None:
    """The image has no checkout: the registry must build from the results JSON, the price
    table and the guardrails table alone (the live smoke walk caught this once)."""
    root = registry.repo_root()
    shipped = tmp_path / "claims" / "docs"
    shipped.mkdir(parents=True)
    for pattern in ("*-results*.json", "prices.json"):
        for src in (root / registry.PRODUCT_DOCS).glob(pattern):
            shutil.copy(src, shipped)
    shutil.copy(root / "docs/guardrails-results.md", shipped)
    got = registry.build(root=tmp_path / "no-checkout", docs_dir=shipped)
    assert {r.key for r in got} == {r.key for r in registry.build()}


def test_the_image_ships_what_the_showcase_reads() -> None:
    """Dockerfile and .dockerignore let through the price table, the guardrails table and the
    recurring sample files; otherwise /stats and the sample download fail on the host."""
    root = registry.repo_root()
    docker = (root / "Dockerfile").read_text("utf-8")
    ignore = (root / ".dockerignore").read_text("utf-8")
    for needle in (
        "docs/prices.json",
        "docs/guardrails-results.md",
        "data/recurring",
        "docs/recorded-assistant-example.json",
    ):
        assert needle in docker, needle
    assert "!products/claims-onboarding/docs/prices.json" in ignore
    assert "!docs/guardrails-results.md" in ignore
    assert "!products/claims-onboarding/docs/recorded-assistant-example.json" in ignore


def test_the_public_summary_has_the_results_and_no_tenant_data(http: TestClient) -> None:
    body = http.get("/ui/summary")  # no token
    assert body.status_code == 200
    data = body.json()
    assert (
        data["mapping"]["heldout_wrong_confident"] == 0
        and "heldout_abstain_rate" in data["mapping"]
    )
    assert "files_processed" not in data and "commit" not in data  # nothing live, nothing tenant's
    names = data["names"]  # the headline is the independent public set, held-out kept beside it
    assert names["independent"]["names"] >= 200 and names["independent"]["clean_documents"] >= 100
    assert 0 < names["independent"]["recall"] < 1 and 0 < names["heldout"]["recall"] < 1


def test_the_recorded_example_endpoint_serves_the_labelled_example(
    http: TestClient, org_a: Org
) -> None:
    r = http.post("/auth/login", data={"username": f"{org_a.tenant.slug}/{org_a.viewer.username}",
                                       "password": PASSWORD})  # fmt: skip
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    body = http.get("/assistant/example", headers=headers)
    assert body.status_code == 200
    data = body.json()
    assert data["question"] and data["items"] and "Recorded example" in data["label"]
    assert http.get("/assistant/example").status_code == 401
