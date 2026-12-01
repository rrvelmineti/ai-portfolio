"""A visitor clicks the whole story in a real browser (ADR 0022).

Not the API: every step is a click or a typed field on the screens, as an analyst and then a
manager. The same test runs three ways:

* in CI and locally against the app served in-process on a seeded scratch database (no model
  keys, so mapping uses the non-model signals and the screens must show that cleanly);
* against a live URL (``E2E_BASE_URL``) with dedicated smoke users, after a deploy.

Set ``E2E_REQUIRE=1`` to fail, rather than skip, when no browser is installed (CI does)."""

from __future__ import annotations

import glob
import os
import re
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from ai_platform_auth import Role
from ai_platform_auth.db import migrate as migrate_auth
from ai_platform_auth.models import Tenant
from ai_platform_common.testing import temporary_database
from ai_platform_guardrails.db import migrate as migrate_guardrails
from ai_platform_observability.db import migrate as migrate_observability
from claims_onboarding.app import create_app
from claims_onboarding.db import migrate as migrate_claims
from claims_onboarding.demo_story import seed_story
from claims_onboarding.ingestion.pipeline import Ingestion
from claims_onboarding.mapping.embed import set_embedder
from sqlalchemy import URL, create_engine
from sqlalchemy.orm import Session, sessionmaker

from .conftest import JWT_SECRET, PASSWORD, make_user
from .mapping_fakes import FakeEmbedder

playwright_sync = pytest.importorskip("playwright.sync_api")
Page = Any
SLOW = 60_000  # ms: a free host and a free-tier model are slow


@dataclass
class Target:
    base: str
    analyst: tuple[str, str]  # (user, password)
    manager: tuple[str, str]
    live: bool


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def e2e_factory(admin_url: URL) -> Iterator[sessionmaker[Session]]:
    """A database of its own with real commits: a browser makes parallel requests, which the
    suite's one-connection test transaction can't serve."""
    migrations = [migrate_auth, migrate_observability, migrate_guardrails, migrate_claims]
    with temporary_database(admin_url, migrations, prefix="claims_e2e") as url:
        engine = create_engine(url)
        yield sessionmaker(bind=engine, expire_on_commit=False)
        engine.dispose()


@pytest.fixture
def target(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Target]:
    if base := os.environ.get("E2E_BASE_URL"):  # a deployed demo, with dedicated smoke users
        env = os.environ
        yield Target(base.rstrip("/"),
                     (env["E2E_ANALYST"], env["E2E_ANALYST_PASSWORD"]),
                     (env["E2E_MANAGER"], env["E2E_MANAGER_PASSWORD"]), live=True)  # fmt: skip
        return
    # only now: a live run needs no database of its own (nor TEST_DATABASE_URL)
    e2e_factory: sessionmaker[Session] = request.getfixturevalue("e2e_factory")
    ingestion: Ingestion = request.getfixturevalue("ingestion")
    from ai_platform_gateway import hooks, set_gateway, set_guard
    from ai_platform_observability.recorder import unregister_recorders
    from ai_platform_observability.redaction import set_content_redactor

    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("RECURRING_AUTO_ACCEPT_TENANTS", "demo")
    set_embedder(FakeEmbedder())
    with e2e_factory() as session:
        tenant = Tenant(id=uuid.uuid4(), slug="demo", name="Demo Tenant (synthetic)")
        session.add(tenant)
        session.flush()
        for name, role in (
            ("demo-admin", Role.ADMIN),
            ("demo-analyst", Role.ANALYST),
            ("demo-reviewer", Role.ANALYST),
            ("demo-manager", Role.MANAGER),
        ):
            make_user(session, tenant, name, role)
        seed_story(session, ingestion)
        session.commit()
    saved = list(hooks.on_call_complete)
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(e2e_factory, ingestion=ingestion),
            host="127.0.0.1",
            port=port,
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    yield Target(f"http://127.0.0.1:{port}", ("demo/demo-analyst", PASSWORD),
                 ("demo/demo-manager", PASSWORD), live=False)  # fmt: skip
    server.should_exit = True
    thread.join(timeout=10)
    unregister_recorders()
    hooks.on_call_complete[:] = saved
    set_guard(None)
    set_gateway(None)
    set_content_redactor(None)
    set_embedder(None)


ENGINES = ("chromium", "firefox", "webkit")


@pytest.fixture
def browser() -> Iterator[Any]:
    """The engine under test: ``E2E_BROWSER`` = chromium (default), firefox or webkit. CI runs
    the visitor walk on all three; the live walk after a deploy stays on Chromium."""
    name = os.environ.get("E2E_BROWSER", "chromium").lower()
    assert name in ENGINES, f"E2E_BROWSER must be one of {ENGINES}"
    with playwright_sync.sync_playwright() as p:
        try:
            if name == "chromium":
                exe = os.environ.get("E2E_CHROMIUM") or next(
                    iter(glob.glob("/opt/pw-browsers/chromium-*/chrome-linux*/chrome")), None
                )
                b = p.chromium.launch(executable_path=exe, args=["--no-sandbox"])
            else:
                b = getattr(p, name).launch()
        except Exception as exc:  # noqa: BLE001 - no browser here
            if os.environ.get("E2E_REQUIRE"):
                raise
            pytest.skip(f"no {name} available: {exc}")
        yield b
        b.close()


class Visitor:
    """One browser tab and the helpers a person would use."""

    def __init__(self, browser: Any, t: Target, outdir: Path) -> None:  # noqa: ANN401
        self.t, self.outdir = t, outdir
        self.ctx = browser.new_context(viewport={"width": 1280, "height": 900},
                                       accept_downloads=True)  # fmt: skip
        self.page: Page = self.ctx.new_page()
        self.page.set_default_timeout(SLOW)
        self.who = ""
        # Any CSP violation, anywhere in the walk, fails it (ADR 0026): the browser logs one to
        # the console and fires `securitypolicyviolation`; both are collected.
        self.csp: list[str] = []
        self.page.on("console", self._console)
        self.page.add_init_script(
            "document.addEventListener('securitypolicyviolation', e => console.error("
            "'CSP-VIOLATION ' + e.violatedDirective + ' ' + e.blockedURI + ' at ' + e.sourceFile));"
        )

    def _console(self, msg: Any) -> None:  # noqa: ANN401 - playwright ConsoleMessage
        text = msg.text
        if "Content Security Policy" in text or "CSP-VIOLATION" in text:
            self.csp.append(text[:300])

    def sign_in_as(self, who: tuple[str, str]) -> None:
        p = self.page
        p.goto(self.t.base + "/ui")
        p.evaluate("sessionStorage.clear()")
        p.goto(self.t.base + "/ui")
        p.fill("#app-user", who[0])
        p.fill("#app-pw", who[1])
        p.click("#app-login button[type=submit]")
        p.wait_for_selector("#app-switch")
        self.who = who[0]

    def go(self, path: str) -> None:
        self.page.goto(self.t.base + path)
        self.page.wait_for_selector("header.app .who strong")

    def clean(self) -> None:
        """No error is showing: no failed-action alert and no red note."""
        p = self.page
        assert p.locator("#app-alert").count() == 0, p.locator("#app-alert").inner_text()
        # a red note is an error, except the seeded "suspicious rule" warning in the drafts list
        red = p.evaluate(
            """() => [...document.querySelectorAll('.note.bad')]
                 .filter(e => !e.closest('#drafts')).map(e => e.textContent.trim().slice(0, 120))"""
        )
        assert red == [], red

    def pick_file(self, selector: str, code: str) -> None:
        """Choose the file of the client whose code starts the option's label (the options are
        filled in after the page loads, so wait for it)."""
        option = self.page.locator(f"{selector} option", has_text=re.compile(rf"^{code} ")).first
        option.wait_for(state="attached")
        self.page.select_option(selector, option.get_attribute("value"))

    def settle_every_column(self) -> None:
        """Mapping: a column left blank goes to 'unmapped'; every suggestion is ticked."""
        p = self.page
        p.wait_for_selector("#save")
        p.evaluate("""() => { document.querySelectorAll('select.pick').forEach(s => {
              if (!s.value && !s.hidden) { s.value = 'unmapped'; } });
            document.querySelectorAll('.ok-box').forEach(b => { b.checked = true; }); }""")
        p.click("#save")

    def where(self, label: str) -> None:
        """A line in the test log: where the visitor is (a failed run is read from these)."""
        picked = self.page.evaluate("""() => { const s = document.querySelector('#pick, #file');
            return s && s.selectedOptions[0] ? s.selectedOptions[0].textContent : ''; }""")
        print(f"[e2e] {label}: {self.page.url.replace(self.t.base, '')} {picked}")  # noqa: T201

    def shot(self, name: str) -> None:
        self.outdir.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(self.outdir / f"{name}.png"), full_page=True)


@pytest.fixture
def visitor(browser: Any, target: Target, tmp_path: Path) -> Iterator[Visitor]:  # noqa: ANN401
    v = Visitor(browser, target, Path(os.environ.get("E2E_ARTIFACTS") or tmp_path / "shots"))
    yield v
    v.ctx.close()
    assert v.csp == [], f"the browser reported Content Security Policy violations: {v.csp}"


def test_a_visitor_clicks_the_whole_story(visitor: Visitor, target: Target,
                                          tmp_path: Path) -> None:  # fmt: skip
    p, v = visitor.page, visitor
    try:
        _story(v, p, tmp_path)
    except BaseException:
        v.shot("failure")
        raise


def _story(v: Visitor, p: Page, tmp_path: Path) -> None:  # noqa: PLR0915
    # ---- signed out: the pitch and the results, not a loading state
    p.goto(v.t.base + "/ui")
    p.wait_for_selector("#metrics .metric")
    assert "After go-live, each weekly file reuses the approved mapping" in p.inner_text("main")
    assert "Loading" not in p.inner_text("#metrics")
    assert "left for a person" in p.inner_text("#metrics")

    # ---- analyst: CVH's corrected file, replacing the one the letter was about
    v.sign_in_as(v.t.analyst)
    v.go("/ui/intake")
    p.click("#samples summary")
    with p.expect_download() as dl:
        p.click("button.dl[data-n='cvh-week1-corrected']")
    sample = tmp_path / "cvh-corrected.txt"
    dl.value.save_as(str(sample))
    p.click("summary:has-text('Upload a new file')")
    cvh_option = p.locator("#client option", has_text=re.compile(r"^CVH ")).first
    cvh_option.wait_for(state="attached")  # the client list fills in after the page loads
    cvh = cvh_option.get_attribute("value")
    p.select_option("#client", cvh)
    p.wait_for_selector("#replaces option:nth-child(2)", state="attached")
    assert "issues sent" in p.eval_on_selector("#replaces", "s => s.selectedOptions[0].textContent")
    p.set_input_files("#file", str(sample))
    with p.expect_response(lambda r: r.request.method == "POST" and "/files" in r.url) as up:
        p.click("#upload")
    new_id = up.value.json()["file_id"]
    # the report of THIS upload (the page also shows another file's report while it loads)
    p.wait_for_selector(f"a:has-text('Next: privacy report')[href*='{new_id}']")
    v.where("after upload")
    v.clean()
    assert "Accepted" in p.inner_text("#out")

    # ---- privacy report, then mapping with the non-model-safe path
    p.click("text=Next: privacy report")
    p.wait_for_selector("text=columns masked")
    v.clean()
    p.click("text=Next: map columns")
    p.wait_for_selector("#run")
    v.where("mapping page")
    p.wait_for_selector("#run:not([disabled])")
    p.click("#run")
    p.wait_for_selector("#save")
    v.where("mapping suggested")
    assert p.locator("#app-alert").count() == 0
    if not v.t.live:  # no model keys here: the page says so plainly, as a note, not an error
        assert "other signals only" in p.inner_text("#out")
    v.settle_every_column()
    p.wait_for_selector("text=moved to Under review by itself")
    v.clean()

    # ---- rules and the comparison with the file it replaces
    p.click("text=run the rules")
    p.wait_for_selector("#run:not([disabled])")
    v.where("CVH rules page")
    p.wait_for_selector("#run:not([disabled])")
    p.click("#run")
    p.wait_for_selector("text=Rules run.")
    v.where("CVH after rules")
    p.wait_for_selector("h2:has-text('Compared with file')")
    v.clean()

    # ---- the new client's file (MDL): map, run rules, draft and edit the letter
    v.go("/ui/mapping")
    v.pick_file("#pick", "MDL")
    p.wait_for_selector("text=No suggestions for this file yet")
    p.wait_for_selector("#run:not([disabled])")
    p.click("#run")
    p.wait_for_selector("#save")
    v.settle_every_column()
    p.wait_for_selector("text=moved to Under review by itself")
    p.click("text=run the rules")
    p.wait_for_selector("#run:not([disabled])")
    p.wait_for_selector("#run:not([disabled])")
    p.click("#run")
    p.wait_for_selector("text=Rules run.")
    mdl_url = p.url
    p.wait_for_selector("#draft")
    p.click("#draft")
    p.wait_for_selector("#l_summary")
    p.fill("#l_summary", "Please send the corrected file by Friday.")
    p.click("#lsave")
    p.wait_for_selector("#l_summary")
    assert p.input_value("#l_summary") == "Please send the corrected file by Friday."
    v.clean()  # 'by Friday' is not personal data

    # ---- manager: approves the letter (not its author), signs off Harborview
    v.sign_in_as(v.t.manager)
    p.goto(mdl_url)
    p.wait_for_selector("#lapprove:not([disabled])")
    p.click("#lapprove")
    p.wait_for_selector("h2:has-text('Issue letter') .badge:has-text('Approved')")
    assert "Issues sent" in p.inner_text("main")
    v.clean()
    # a refused action is never silent: the alert says why (a manager can't run rules)
    mdl_id = mdl_url.split("file=")[1]
    p.evaluate("(id) => App.api('/files/' + id + '/rules/run', {method: 'POST'})", mdl_id)
    p.wait_for_selector("#app-alert")
    assert "That didn't work" in p.inner_text("#app-alert")
    p.click("#app-alert-x")
    v.go("/ui/signoff")
    v.pick_file("#file", "HHP")
    p.wait_for_selector("#go")
    p.click("#go")
    p.wait_for_selector("text=the file and its client are live")
    v.clean()

    # ---- Bluewater's exception: the analyst settles the changed column, the manager accepts
    v.sign_in_as(v.t.analyst)
    v.go("/ui/exceptions")
    card = p.locator(".card:has-text('BWB')").first
    card.wait_for()
    assert "not in the standard layout" in card.inner_text()
    suggest = card.locator(".suggest-go")
    if suggest.count() and suggest.is_enabled():
        suggest.click()
        p.wait_for_selector(".card:has-text('BWB') >> text=Decide the columns on Mapping")
    p.click(".card:has-text('BWB') >> text=Decide the columns on Mapping")
    p.wait_for_selector("#save")
    assert "carried" in p.inner_text("#out")
    v.settle_every_column()
    p.wait_for_selector("text=moved to Under review by itself")
    exc_url = v.t.base + "/ui/exceptions"
    p.goto(exc_url)
    p.wait_for_selector(".rules-go")
    p.click(".rules-go")
    p.wait_for_selector(".steps-path li.done >> nth=1")
    v.clean()
    v.sign_in_as(v.t.manager)
    p.goto(exc_url)
    p.fill(".note-in", "Checked the new column and the counts.")
    p.click(".accept-go")
    p.wait_for_selector("text=Nothing is waiting")
    v.clean()

    # ---- a phone: nothing runs off the side of the screen (the assistant box included)
    p.set_viewport_size({"width": 375, "height": 800})
    for path in ("/ui", "/ui/clients", "/ui/intake", "/ui/mapping", "/ui/rules",
                 "/ui/exceptions", "/ui/metrics"):  # fmt: skip
        v.go(path)
        over = p.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        culprits = p.evaluate(
            """() => [...document.querySelectorAll('main *')].filter(e => !e.closest('.scroll')
                 && e.getBoundingClientRect().right > window.innerWidth + 1)
                 .slice(0, 5).map(e => e.tagName + '#' + e.id + '.' + e.className)"""
        )
        assert over <= 1, f"{path} is {over}px wider than a 375px screen: {culprits}"


def test_the_action_buttons_wait_for_the_file_list(visitor: Visitor, target: Target) -> None:
    """On a slow host the file list arrives late. A button that acts on "the chosen file" must be
    off until there is one: the live walk once clicked Suggest with no file and nothing happened."""
    if target.live:
        pytest.skip("needs a slowed network; the in-process run covers it")
    p = visitor.page
    visitor.sign_in_as(target.analyst)

    def slow(route: Any) -> None:  # noqa: ANN401
        time.sleep(1.5)
        route.continue_()

    p.route(re.compile(r".*/files$"), slow)
    for path, button in (("/ui/mapping", "#run"), ("/ui/rules", "#run"), ("/ui/rules", "#suggest")):
        p.goto(target.base + path)
        p.wait_for_selector(button, state="attached")
        assert p.is_disabled(button), f"{path} {button} was clickable before a file was chosen"
        p.wait_for_selector("#pick option", state="attached")
        visitor.clean()


HOSTILE = '<img src=x onerror="window.__pwned=1">Oakmont <script>window.__pwned=1</script>'


def _no_injection(p: Page, where: str) -> None:
    """Nothing in the page came from a client name as markup: no image, no script, no flag."""
    assert p.evaluate("() => window.__pwned") is None, f"{where}: script ran"
    assert p.locator("img[src='x']").count() == 0, f"{where}: markup injected"


def test_a_brand_new_client_first_upload_errors_and_escaping(
    visitor: Visitor, target: Target, tmp_path: Path
) -> None:
    p, v = visitor.page, visitor
    code = f"NEW{uuid.uuid4().hex[:6].upper()}"
    try:
        v.sign_in_as(v.t.analyst)

        # ---- the one error parser: every kind of failure gives a reason and a next step
        v.go("/ui/clients")
        p.wait_for_selector("#out table")  # the page has finished loading and wired its form
        cases = [
            (
                {"status": 422, "body": {"detail": [{"loc": ["body", "code"], "type": "missing"}]}},
                "Client code is required",
                "Correct the field",
            ),
            (
                {
                    "status": 422,
                    "body": {
                        "status": "rejected",
                        "report": {"rejected_reasons": ["the file is empty"]},
                    },
                },
                "the file is empty",
                "isn't empty",
            ),
            (
                {"status": 409, "body": {"detail": "That client code exists."}},
                "That client code exists.",
                "try again",
            ),
            (
                {
                    "status": 429,
                    "body": {
                        "detail": "No AI calls left today.",
                        "resets_at": "2030-01-02T00:00:00+00:00",
                    },
                },
                "No AI calls left today.",
                "Try again after",
            ),
            ({"status": 500, "body": {}}, "HTTP 500", "Nothing was changed"),
            ({"status": 0, "body": {}, "network": True}, "couldn't be reached", "connection"),
            ({"status": 403, "body": {}}, "role can't do this", "analyst"),
        ]
        for res, reason, nxt in cases:
            got = p.evaluate("(r) => App.explain(r)", res)
            assert reason in got["reason"] and nxt in got["next"], (res, got)

        # ---- a refused form keeps what was typed and says why, inline and announced
        v.go("/ui/clients")
        p.fill("#nc-code", code)
        p.click("#nc-go")  # no name
        p.wait_for_selector("#nc-msg [role=alert]")
        assert "Enter the client's name" in p.inner_text("#nc-msg")
        assert p.input_value("#nc-code") == code  # not cleared
        p.fill("#nc-name", HOSTILE)
        p.click("#nc-go")
        p.wait_for_selector("#nc-msg .note.ok")
        _no_injection(p, "clients")
        p.wait_for_selector(f"#out tr:has-text('{code}')")  # the list refreshes after the create
        assert "<img" in p.inner_text("#out")  # shown as text, not run

        # ---- the new client's first upload, from the link the form gives
        p.click("#nc-msg a:has-text('Upload its first file')")
        p.wait_for_selector("#client")
        p.wait_for_selector(f"#client option:has-text('{code}')", state="attached")
        _no_injection(p, "intake")

        # a zero-byte file: the banner says the real reason and the next step, announced
        empty = tmp_path / "empty.csv"
        empty.write_bytes(b"")
        p.set_input_files("#file", str(empty))
        p.click("#upload")
        p.wait_for_selector("#app-alert[role=alert]")
        banner = p.inner_text("#app-alert").lower()
        assert "empty" in banner and "choose a file that isn't empty" in banner, banner
        assert "http 422" not in banner

        # a real file goes through
        good = tmp_path / "first.csv"
        good.write_text("Claim ID,Billed Amount\nC1,10.50\nC2,20.00\n", encoding="utf-8")
        p.set_input_files("#file", str(good))
        with p.expect_response(lambda r: r.request.method == "POST" and "/files" in r.url) as up:
            p.click("#upload")
        assert up.value.status in (200, 201)
        p.wait_for_selector(
            f"a:has-text('Next: privacy report')[href*='{up.value.json()['file_id']}']"
        )
        _no_injection(p, "intake after upload")

        # ---- the name never runs on the other screens or in the assistant
        for path in ("/ui/mapping", "/ui/rules", "/ui/exceptions", "/ui/signoff", "/ui/clients"):
            v.go(path)
            p.wait_for_timeout(500)
            _no_injection(p, path)
        p.fill("#ask-q", f"What's blocking {code}?")
        p.click("#ask-go")
        p.wait_for_selector("#ask-out p")
        p.wait_for_timeout(500)
        _no_injection(p, "assistant")
    except BaseException:
        v.shot("failure-new-client")
        raise


SCREENS = ("/ui/clients", "/ui/intake", "/ui/mapping", "/ui/rules", "/ui/exceptions",
           "/ui/signoff", "/ui/privacy", "/ui/metrics")  # fmt: skip


def test_early_clicks_and_submits_do_nothing_on_every_screen(visitor: Visitor) -> None:
    """With the API stalled, a visitor who types, clicks and submits before a screen has loaded
    must not reload the page, lose what they typed, or fire an action (hardening after two
    live-walk failures of this kind). The API is released afterwards and the screen must
    finish loading and come alive."""
    p, v = visitor.page, visitor
    v.sign_in_as(v.t.analyst)
    held: list[Any] = []
    posted: list[str] = []
    stalling = {"on": False}

    def stall(route: Any) -> None:  # noqa: ANN401 - playwright Route
        req = route.request
        path = req.url.replace(v.t.base, "")
        if stalling["on"] and req.resource_type in ("fetch", "xhr") and "/ui/static" not in path:
            if req.method != "GET":
                posted.append(f"{req.method} {path}")
            held.append(route)  # answered only when the test lets the API through
        else:
            route.continue_()

    typed_js = """() => [...document.querySelectorAll(
        'main input:not([type=file]):not([type=checkbox]):not([hidden]), main textarea')]
      .filter(e => e.offsetParent !== null && !e.disabled && !e.readOnly)
      .map((e, i) => { e.dataset.early = i; e.value = 'typed-' + i; return i; })"""
    hit_js = """() => {
        document.querySelectorAll('main button, main input[type=submit]').forEach(b => b.click());
        document.querySelectorAll('main form').forEach(f => {
          try { f.requestSubmit(); } catch (e) {
            f.dispatchEvent(new Event('submit', {cancelable: true, bubbles: true})); }
        });
      }"""
    value_js = """(i) => { const e = document.querySelector(`[data-early='${i}']`);
                          return e ? e.value : null; }"""
    p.route("**/*", stall)
    try:
        for path in SCREENS:
            held.clear()
            posted.clear()
            stalling["on"] = True
            p.goto(v.t.base + path, wait_until="domcontentloaded")
            p.wait_for_selector("main")
            p.evaluate("() => { window.__early = 1; }")  # gone if the page reloads
            texts = p.evaluate(typed_js)
            p.evaluate(hit_js)
            p.wait_for_timeout(300)
            assert p.evaluate("() => window.__early") == 1, f"{path}: reloaded on early input"
            assert p.url.split("?")[0] == v.t.base + path, p.url
            assert p.locator("html[data-ready='1']").count() == 0, f"{path}: not held"
            for i in texts:
                assert p.evaluate(value_js, i) in (f"typed-{i}", None), f"{path}: input {i} lost"
            assert posted == [], f"{path}: an early click fired {posted}"
            # let the API through: the screen finishes loading and its buttons come alive
            stalling["on"] = False
            for route in held:
                route.continue_()
            p.wait_for_selector("html[data-ready='1']")
            assert p.locator("main [data-boot]").count() == 0, path
            assert p.evaluate("() => window.__early") == 1, f"{path}: reloaded while loading"
    except BaseException:
        v.shot("failure-early-submit")
        raise
    finally:
        stalling["on"] = False
        p.unroute("**/*")


# ----------------------------------------------- the sliding session (ADR 0026), on a fake clock


def _token(p: Page) -> str | None:
    found: str | None = p.evaluate(
        "() => sessionStorage.getItem(Object.keys(sessionStorage)"
        ".find(k => !k.endsWith('_tenant') && !k.endsWith('_notice')))"
    )
    return found


def _signed_out_with(p: Page, text: str) -> None:
    p.wait_for_selector("#signin")  # the page reloaded to the sign-in card
    assert text in p.inner_text("#signin [role=alert]")
    assert _token(p) is None


def test_the_session_renews_while_the_visitor_is_active(visitor: Visitor) -> None:
    p, v = visitor.page, visitor
    p.clock.install()
    v.sign_in_as(v.t.analyst)
    first = _token(p)
    p.clock.run_for("08:00")  # eight quiet minutes: not yet inactive, the token is half used
    with p.expect_request(lambda r: r.url.endswith("/auth/renew")) as renewal:
        p.keyboard.press("Shift")  # activity
    assert renewal.value.method == "POST"
    p.wait_for_function(
        "(t) => sessionStorage.getItem(Object.keys(sessionStorage)"
        ".find(k => !k.endsWith('_tenant'))) !== t",
        arg=first,
    )
    assert _token(p) != first and p.locator("#signin").count() == 0  # still signed in


def test_idle_for_fifteen_minutes_warns_at_one_minute_then_clears_the_token(
    visitor: Visitor,
) -> None:
    p, v = visitor.page, visitor
    p.clock.install()
    v.sign_in_as(v.t.analyst)
    p.clock.run_for("13:50")
    assert p.locator("#session-warning").count() == 0
    p.clock.run_for("00:20")  # 14:10: one minute (and a little) left
    warning = p.locator("#session-warning[role=alert]")
    assert warning.count() == 1 and "1 minute" in warning.inner_text()
    with p.expect_response(lambda r: r.url.endswith("/auth/renew")):
        p.keyboard.press("Shift")  # staying active dismisses the idle warning and renews
    p.wait_for_load_state("networkidle")  # nothing in flight when the clock moves on
    assert p.locator("#session-warning").count() == 0
    p.clock.run_for("14:10")
    assert p.locator("#session-warning[role=alert]").count() == 1
    p.clock.run_for("01:00")  # nobody came back: signed out, token gone
    _signed_out_with(p, "15 minutes of inactivity")


def test_the_session_ends_at_sixty_minutes_however_active_the_visitor_is(
    visitor: Visitor,
) -> None:
    p, v = visitor.page, visitor
    p.clock.install()
    v.sign_in_as(v.t.analyst)
    for _ in range(10):  # active every few minutes for 58 minutes: renewed, never idle
        p.clock.run_for("05:48")
        p.keyboard.press("Shift")
    assert p.locator("#signin").count() == 0
    p.clock.run_for("01:00")  # past 59 minutes: the hard stop is announced
    warning = p.locator("#session-warning[role=alert]")
    assert warning.count() == 1 and "60-minute session" in warning.inner_text()
    p.keyboard.press("Shift")  # activity does not postpone the absolute limit
    assert p.locator("#session-warning").count() == 1
    p.clock.run_for("01:30")
    _signed_out_with(p, "60-minute session ended")


@pytest.mark.parametrize("late", ["a good answer", "a 401"])
def test_a_late_renewal_answer_never_undoes_the_end_of_the_session(
    visitor: Visitor, late: str
) -> None:
    """The race behind #52, deterministic and without a reload: a renewal is held in flight, the
    idle limit ends the session (the page's reload is replaced by a counter, so the page stays
    alive), then the renewal's answer is released. It must neither bring the token back nor
    replace the idle notice with another reason."""
    p, v = visitor.page, visitor
    p.clock.install()
    v.sign_in_as(v.t.analyst)
    held: list[Any] = []

    def hold(route: Any) -> None:  # noqa: ANN401 - playwright Route
        if route.request.url.endswith("/auth/renew"):
            held.append(route)  # in flight until the test lets it go
        else:
            route.continue_()

    p.route("**/*", hold)
    try:
        p.evaluate(
            "() => { window.__reloads = 0; "
            "App.testSeam.replaceReload(() => { window.__reloads += 1; }); }"
        )
        p.clock.run_for("08:00")
        p.keyboard.press("Shift")  # activity: a renewal is sent and held
        for _ in range(100):
            if held:
                break
            p.wait_for_timeout(50)
        assert len(held) == 1
        p.clock.run_for("15:10")  # idle limit reached while the renewal is in flight
        assert p.evaluate("() => window.__reloads") == 1  # the session ended (reload replaced)
        assert _token(p) is None
        if late == "a 401":
            held[0].fulfill(
                status=401,
                content_type="application/json",
                body='{"detail": "Session limit reached: sign in again"}',
            )
        else:
            held[0].continue_()  # the server answers with a fresh, valid token
        p.wait_for_timeout(800)  # the page processes the late answer
        assert _token(p) is None, "a late renewal answer brought the cleared token back"
        notice = p.evaluate(
            "() => sessionStorage.getItem(Object.keys(sessionStorage)"
            ".find(k => k.endsWith('_notice')))"
        )
        assert notice and "15 minutes of inactivity" in notice, notice  # not "60-minute"
        assert p.evaluate("() => window.__reloads") == 1  # and no second sign-out was started
    finally:
        p.unroute("**/*")
