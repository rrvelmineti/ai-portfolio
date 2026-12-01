"""The local walkthrough story: client 12 masked, client 2 at issues_sent, client 5 at
ready_for_signoff (mappings approved by the analyst) and one suspicious AI draft."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from ai_platform_auth import PermissionDenied, Role, TenantScope
from ai_platform_auth.models import Tenant, User
from claims_onboarding import service
from claims_onboarding.app import create_app
from claims_onboarding.demo_story import StoryError, corrected_file, seed_story
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.models import ClaimsFile, Client, FileStatus, RuleDefinition
from claims_onboarding.rules import service as rules
from claims_onboarding.summary import results_numbers
from claims_onboarding.synthetic.formats import read
from claims_onboarding.synthetic.profiles import CLIENTS
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, PASSWORD, make_user


@pytest.fixture
def demo(session: Session) -> Tenant:
    tenant = Tenant(id=uuid.uuid4(), slug="demo", name="Demo Tenant (synthetic)")
    session.add(tenant)
    session.flush()
    for name, role in (("demo-admin", Role.ADMIN), ("demo-analyst", Role.ANALYST),
                       ("demo-reviewer", Role.ANALYST)):  # fmt: skip
        make_user(session, tenant, name, role)
    return tenant


def test_story_needs_the_demo_tenant_and_users(session: Session, ingestion: Ingestion) -> None:
    with pytest.raises(StoryError, match="seed_demo.py"):
        seed_story(session, ingestion)
    tenant = Tenant(id=uuid.uuid4(), slug="demo", name="Demo")
    session.add(tenant)
    session.flush()
    with pytest.raises(StoryError, match="demo users missing"):
        seed_story(session, ingestion)


def test_corrected_file_drops_the_planted_error_rows() -> None:
    import json

    from claims_onboarding.synthetic.dictionary import SYNTHETIC_DIR

    profile = next(c for c in CLIENTS if c.number == 5)
    manifest = json.loads((SYNTHETIC_DIR / "manifest.json").read_text("utf-8"))
    entry = next(e for e in manifest["files"] if e["client"] == 5 and e["week"] == 1)
    name, data = corrected_file(profile, entry)
    assert name == "week1-corrected.csv"
    _, rows = read(profile.fmt, data)
    errors = json.loads((SYNTHETIC_DIR / entry["error_key"]["path"]).read_text("utf-8"))
    assert len(rows) == entry["rows"] - len({e["row"] for e in errors["errors"]})


def test_story_seeds_each_screen(session: Session, demo: Tenant, ingestion: Ingestion) -> None:
    out = seed_story(session, ingestion)
    assert (out["client12_status"], out["client2_status"], out["client5_status"]) == (
        FileStatus.MASKED, FileStatus.ISSUES_SENT, FileStatus.READY_FOR_SIGNOFF)  # fmt: skip
    scope = TenantScope(demo.id)
    codes = set(session.scalars(select(Client.code).where(Client.tenant_id == demo.id)))
    assert "MDL" in codes and len(codes) == 11
    assert (
        session.scalar(
            select(ClaimsFile).where(
                ClaimsFile.tenant_id == demo.id, ClaimsFile.status == FileStatus.RECEIVED
            )
        )
        is None
    )
    # the AI draft is pending and suspicious on client 2's file
    draft = session.scalar(select(RuleDefinition).where(
        RuleDefinition.tenant_id == demo.id, RuleDefinition.status == "draft"))  # fmt: skip
    assert draft is not None and draft.target_field == "paid_date" and draft.kind == "ai"
    by_name = {
        u.username: u for u in session.scalars(select(User).where(User.tenant_id == demo.id))
    }
    preview = rules.preview(session, scope, uuid.UUID(out["client2"]),
                            ingestion.file_keys, field="paid_date", type_="not_after",
                            params={"field": "service_date"}, severity="warning")  # fmt: skip
    assert preview["suspicious"] is True
    # client 5: the analyst who approved the mappings can't sign off; demo-admin can
    f5 = uuid.UUID(out["client5"])
    with pytest.raises(PermissionDenied):
        service.sign_off(session, scope, by_name["demo-analyst"], f5, approve=True)
    service.sign_off(session, scope, by_name["demo-admin"], f5, approve=True)
    assert service.get_file(session, scope, f5).status == FileStatus.LIVE
    # idempotent unless reset
    assert "already seeded" in seed_story(session, ingestion)["story"]
    again = seed_story(session, ingestion, reset=True)
    assert again["client5_status"] == FileStatus.READY_FOR_SIGNOFF


@pytest.fixture
def http(ingestion: Ingestion, session_factory: sessionmaker[Session], session: Session,
         demo: Tenant, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:  # fmt: skip
    from ai_platform_gateway import hooks, set_gateway, set_guard
    from ai_platform_observability.recorder import unregister_recorders
    from ai_platform_observability.redaction import set_content_redactor

    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    seed_story(session, ingestion)
    session.commit()
    saved = list(hooks.on_call_complete)
    with TestClient(create_app(session_factory, ingestion=ingestion)) as c:
        yield c
    unregister_recorders()
    hooks.on_call_complete[:] = saved
    set_guard(None)
    set_gateway(None)
    set_content_redactor(None)


def _login(c: TestClient, username: str) -> dict[str, str]:
    r = c.post("/auth/login", data={"username": f"demo/{username}", "password": PASSWORD})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_walkthrough_endpoints(http: TestClient) -> None:
    h = _login(http, "demo-analyst")
    files = http.get("/files", headers=h).json()
    statuses = sorted(f["status"] for f in files)
    # client 2, client 12 and client 5, then client 7's four files (live, accepted, auto-accepted
    # and the exception that is still waiting)
    assert statuses.count("issues_sent") == statuses.count("ready_for_signoff") == 1
    assert statuses.count("accepted") == 2 and statuses.count("live") == 1
    ready = next(f for f in files if f["status"] == "ready_for_signoff")
    one = http.get("/files", params={"client_id": ready["client_id"]}, headers=h).json()
    assert [f["id"] for f in one] == [ready["id"]]
    assert http.get(f"/files/{ready['id']}", headers=h).json()["mapping_approvers"] == [
        "demo-analyst"]  # fmt: skip
    # the AI draft, annotated against client 2's file
    issues = next(f for f in files if f["status"] == "issues_sent")
    drafts = http.get("/rules", params={"status": "draft", "file_id": issues["id"]},
                      headers=h).json()  # fmt: skip
    assert len(drafts) == 1 and drafts[0]["suspicious"] is True
    assert drafts[0]["flagged"] > 0.2 * drafts[0]["rows"]
    plain = http.get("/rules", params={"status": "draft"}, headers=h).json()
    assert plain[0]["suspicious"] is None
    # home-screen numbers: a live count plus the committed results
    s = http.get("/summary", headers=h).json()
    assert s["files_processed"] == 7  # three stories plus client 7's four files
    assert s["mapping"]["heldout_wrong_confident"] == 0
    assert s["rules_agreement"]["matched"] == s["rules_agreement"]["keyed_errors"] == 681
    assert s["privacy"]["pii_columns_unmasked"] == 0
    # sign-off: the analyst is refused; demo-admin (who approved nothing) can
    r = http.post(f"/files/{ready['id']}/signoff", json={"approve": True}, headers=h)
    assert r.status_code == 403
    r = http.post(f"/files/{ready['id']}/signoff", json={"approve": True},
                  headers=_login(http, "demo-admin"))  # fmt: skip
    assert r.status_code == 201, r.text


def test_results_numbers_without_docs(tmp_path: Path) -> None:
    assert results_numbers(tmp_path) == {"mapping": None, "rules_agreement": None,
                                         "privacy": None, "names": None}  # fmt: skip


def test_every_screen_and_its_assets(http: TestClient) -> None:
    from claims_onboarding.ui import PAGES

    for path in PAGES:
        r = http.get(path)
        assert r.status_code == 200, path
        assert "script-src 'self'" in r.headers["content-security-policy"]
        assert '<header class="app">' in r.text and "/ui/static/app.js" in r.text
        assert "JSON.stringify(e.values" not in r.text  # no raw JSON on screen
    css, js = http.get("/ui/static/app.css"), http.get("/ui/static/app.js")
    assert css.headers["content-type"].startswith("text/css") and "badge" in css.text
    assert js.headers["content-type"].startswith("text/javascript") and "sessionStorage" in js.text
    assert http.get("/ui/static/nope.js").status_code == 404


def test_home_labels_the_numbers_honestly(http: TestClient) -> None:
    # the screen's markup and its external script (no inline script: strict CSP)
    page = http.get("/ui").text + http.get("/ui/static/home.js").text
    assert page.index("Wrong-confident suggestions") < page.index("Mapping accuracy")
    assert "Mapping accuracy on the suggestions it makes (synthetic held-out clients" in page
    assert "left for a person" in page  # the 100% is on suggestions; the rest goes to a person
    # a signed-out visitor sees the pitch and the results, not a loading state
    assert "After go-live, each weekly file reuses the approved mapping" in page
    assert 'href="/ui/exceptions"' in page and 'href="/ui/metrics"' in page
    assert "Synthetic data; see results docs for method and caveats." in page


def test_guest_logins_and_the_public_profiles_page(
    http: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert http.get("/ui/guests").json() == []  # local: nothing configured
    monkeypatch.setenv("DEMO_ANALYST_PASSWORD", "analyst-pw-for-test")
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", "admin-pw-never-shown")
    guests = http.get("/ui/guests")
    assert guests.json() == [
        {"username": "demo/demo-analyst", "role": "analyst", "password": "analyst-pw-for-test"}
    ]
    assert "admin-pw-never-shown" not in guests.text and "demo-admin" not in guests.text
    page = http.get("/ui/profiles")  # public, no sign-in
    assert page.status_code == 200 and "22/40" in page.text and "349 MB" in page.text
    monkeypatch.setenv("DEPLOY_PROFILE", "light")
    s = http.get("/summary", headers=_login(http, "demo-analyst")).json()
    assert s["profile"] == "light" and s["mapping"]["heldout_wrong_confident"] == 0
    assert "/ui/profiles" in http.get("/ui").text + http.get("/ui/static/home.js").text


def test_a_usage_cap_answers_429_with_when_it_resets(http: TestClient) -> None:
    from datetime import UTC, datetime, timedelta

    from ai_platform_demo.usage import DemoLimitReached
    from ai_platform_gateway import PreCall, before_call

    resets = datetime.now(UTC) + timedelta(hours=2)

    def cap(_pre: PreCall) -> None:
        raise DemoLimitReached("global_daily", resets)

    files = http.get("/files", headers=_login(http, "demo-analyst")).json()
    masked = next(f for f in files if f["status"] == "masked")
    before_call.append(cap)
    try:
        r = http.post(f"/files/{masked['id']}/suggestions", json={"alias": "gemini-35-flash-lite"},
                      headers=_login(http, "demo-analyst"))  # fmt: skip
    finally:
        before_call.remove(cap)
    assert r.status_code == 429 and r.json()["detail"].startswith("Demo limit reached.")
    assert 7000 <= int(r.headers["Retry-After"]) <= 7200


def test_demo_ai_caps_installs_metering(
    session_factory: sessionmaker[Session], ingestion: Ingestion, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ai_platform_demo.metering import uninstall_metering
    from ai_platform_gateway import before_call

    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("DEMO_AI_CAPS", "true")
    try:
        create_app(session_factory, ingestion=ingestion)
        assert len(before_call) == 1
    finally:
        uninstall_metering()
    assert before_call == []


def test_root_redirects_to_the_home_screen(http: TestClient) -> None:
    r = http.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/ui"
    assert http.get("/").url.path == "/ui"  # followed: the home screen


def test_story_has_a_recurring_client_with_a_clean_file_and_an_exception(
    session: Session, demo: Tenant, ingestion: Ingestion
) -> None:
    """Client 7: live with two accepted files, one file auto-accepted, one waiting."""
    from claims_onboarding.models import RecurringCheck, RecurringOutcome
    from claims_onboarding.recurring import service as recurring

    seed_story(session, ingestion)
    scope = TenantScope(demo.id)
    bwb = session.scalar(select(Client).where(Client.tenant_id == demo.id, Client.code == "BWB"))
    assert bwb is not None
    checks = {c.outcome: c for c in session.scalars(
        select(RecurringCheck).where(RecurringCheck.tenant_id == demo.id,
                                     RecurringCheck.client_id == bwb.id))}  # fmt: skip
    assert RecurringOutcome.AUTO_ACCEPTED in checks and RecurringOutcome.EXCEPTION in checks
    assert [r["kind"] for r in checks[RecurringOutcome.EXCEPTION].reasons] == ["schema_added"]
    assert len(recurring.exceptions(session, scope)) == 1
    assert len(recurring.recent_auto_accepted(session, scope, days=7)) == 1
    # the switch the story needed is put back
    import os

    assert "RECURRING_AUTO_ACCEPT_TENANTS" not in os.environ or os.environ[
        "RECURRING_AUTO_ACCEPT_TENANTS"] != "demo"  # fmt: skip


def test_live_metrics_count_the_story(session: Session, demo: Tenant, ingestion: Ingestion) -> None:
    from claims_onboarding.showcase.metrics import live_metrics

    seed_story(session, ingestion)
    m = live_metrics(session, TenantScope(demo.id))
    assert m["files"]["processed"] == 7 and m["files"]["rows"] > 0
    assert m["recurring"]["auto_accepted"] == 1 and m["recurring"]["waiting"] == 1
    assert m["recurring"]["exceptions_by_reason"] == {"schema_added": 1}
    assert m["recurring"]["auto_accept_rate"] == pytest.approx(
        1 / 3
    )  # week 2 (manager), clean week 4, week 3 waiting
    assert m["rules"]["failing_rule_results"] > 0  # client 2's file fails rules
    assert m["time_to_ready"]["files"] >= 3 and m["time_to_ready"]["median_seconds"] is not None
    assert m["ai"]["calls"] == 0 and m["ai"]["estimated_per_file_usd"] == 0
