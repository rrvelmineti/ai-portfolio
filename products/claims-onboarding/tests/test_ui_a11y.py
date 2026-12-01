"""Accessibility of every screen, in a real browser (QA, ADR 0026): axe-core fails the build on
serious or critical issues (contrast and labels included), keyboard focus is reachable, visible
and in reading order, and the screens reflow at 200 % and 400 % zoom without sideways scrolling.

Runs in-process on the seeded story, or against a live URL (``E2E_BASE_URL``) like the walk."""

from __future__ import annotations

from typing import Any

import pytest
from axe_playwright_python.sync_playwright import Axe

from .test_ui_e2e import (  # noqa: F401 - fixtures
    Target,
    Visitor,
    browser,
    e2e_factory,
    target,
    visitor,
)

__all__ = ["browser", "e2e_factory", "target", "visitor"]

SIGNED_IN = ("/ui", "/ui/clients", "/ui/intake", "/ui/privacy", "/ui/mapping", "/ui/rules",
             "/ui/signoff", "/ui/exceptions", "/ui/metrics", "/ui/profiles")  # fmt: skip
SIGNED_OUT = ("/ui", "/ui/profiles", "/ui/clients")  # the pitch, a public page, the sign-in card
BLOCKING = ("serious", "critical")
TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "best-practice"]


def _wait_loaded(p: Any) -> None:  # noqa: ANN401 - playwright Page
    p.wait_for_selector("html[data-ready='1'], #signin", timeout=60_000)
    p.wait_for_timeout(300)  # late paint: tables, badges


def _violations(p: Any) -> list[str]:  # noqa: ANN401
    result = Axe().run(p, options={"runOnly": {"type": "tag", "values": TAGS}})
    out = []
    for v in result.response["violations"]:
        if v["impact"] in BLOCKING:
            targets = ", ".join(" ".join(n["target"]) for n in v["nodes"][:3])
            out.append(f"{v['impact']}: {v['id']} ({len(v['nodes'])}) {v['help']} [{targets}]")
    return out


def test_axe_finds_nothing_serious_on_any_screen_signed_out(visitor: Visitor) -> None:
    p = visitor.page
    problems: list[str] = []
    for path in SIGNED_OUT:
        p.goto(visitor.t.base + path)
        _wait_loaded(p)
        problems += [f"{path} (signed out) {v}" for v in _violations(p)]
    assert problems == [], "\n".join(problems)


def test_axe_finds_nothing_serious_on_any_screen_signed_in(visitor: Visitor) -> None:
    visitor.sign_in_as(visitor.t.analyst)
    p = visitor.page
    problems: list[str] = []
    for path in SIGNED_IN:
        visitor.go(path)
        _wait_loaded(p)
        problems += [f"{path} {v}" for v in _violations(p)]
    assert problems == [], "\n".join(problems)


FOCUSABLE = (
    "a[href], button, input:not([type=hidden]), select, textarea, summary, "
    "[tabindex]:not([tabindex='-1'])"
)
MARK_JS = """(sel) => {
  const vis = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'
      && !e.disabled && !e.closest('[hidden]')
      && !e.closest('details:not([open]) > :not(summary)'); };
  const list = [...document.querySelectorAll(sel)].filter(vis);
  list.forEach((e, i) => e.setAttribute('data-f', String(i)));
  return list.length;
}"""
FOCUS_JS = """() => { const e = document.activeElement;
  if (!e || e === document.body || !e.hasAttribute('data-f')) return null;
  const s = getComputedStyle(e);
  return {i: Number(e.getAttribute('data-f')), tag: e.tagName.toLowerCase(),
          outline: s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0,
          shadow: s.boxShadow !== 'none',
          name: (e.textContent || e.value || e.id || '').trim().slice(0, 30)}; }"""


def test_keyboard_focus_is_reachable_visible_and_in_reading_order(visitor: Visitor) -> None:
    visitor.sign_in_as(visitor.t.analyst)
    p = visitor.page
    problems: list[str] = []
    for path in SIGNED_IN:
        visitor.go(path)
        _wait_loaded(p)
        total = p.evaluate(MARK_JS, FOCUSABLE)
        assert total > 0, path
        p.evaluate(
            "() => { document.activeElement && document.activeElement.blur(); "
            "window.scrollTo(0, 0); }"
        )
        seen: list[int] = []
        for _ in range(total + 3):
            p.keyboard.press("Tab")
            f = p.evaluate(FOCUS_JS)
            if f is None:  # left the page content (browser chrome / back to the top)
                break
            if not (f["outline"] or f["shadow"]):
                problems.append(f"{path}: focus not visible on <{f['tag']}> {f['name']!r}")
            if seen and f["i"] <= seen[-1]:  # wrapped round to the top: the page is done
                break
            seen.append(f["i"])
        missed = sorted(set(range(total)) - set(seen))
        if missed:
            problems.append(
                f"{path}: {len(missed)} of {total} controls never got focus: {missed[:5]}"
            )
        if seen != sorted(seen):
            problems.append(f"{path}: focus order differs from reading order: {seen[:12]}")
    assert problems == [], "\n".join(problems)


@pytest.mark.parametrize(("width", "label"), [(640, "200% zoom"), (320, "400% zoom (reflow)")])
def test_screens_reflow_at_zoom_without_sideways_scrolling(
    visitor: Visitor, width: int, label: str
) -> None:
    visitor.sign_in_as(visitor.t.analyst)
    p = visitor.page
    p.set_viewport_size({"width": width, "height": 800})
    problems: list[str] = []
    for path in SIGNED_IN:
        visitor.go(path)
        _wait_loaded(p)
        wide = p.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        if wide > 1:
            culprit = p.evaluate(
                """() => { const w = window.innerWidth; let worst = null, over = 0;
                  document.querySelectorAll('body *').forEach(e => {
                    if (e.closest('.scroll')) return;  // a table in its own scroll box is fine
                    const r = e.getBoundingClientRect();
                    if (r.right - w > over) {
                      over = r.right - w; worst = e.tagName + '#' + e.id + '.' + e.className; } });
                  return worst; }"""
            )
            problems.append(f"{path} @ {label}: page scrolls sideways by {wide}px ({culprit})")
        clipped = p.evaluate(
            """() => [...document.querySelectorAll('a[href], button, input, select, textarea')]
              .filter(e => { const r = e.getBoundingClientRect();
                return r.width > 0 && !e.closest('.scroll')
                && !e.closest('[hidden]') && r.right > window.innerWidth + 1; })
              .map(e => e.tagName + '#' + e.id).slice(0, 4)"""
        )
        if clipped:
            problems.append(f"{path} @ {label}: controls cut off at the right edge: {clipped}")
        problems += [f"{path} @ {label} {v}" for v in _violations(p)]
    assert problems == [], "\n".join(problems)
