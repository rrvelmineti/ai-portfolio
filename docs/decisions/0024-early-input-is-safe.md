# 0024 · Early input is safe on every screen

Status: accepted

## Context

Two live-walk failures had one cause: a click or submit arrived before a screen had finished
loading. "Suggest" ran before the file list existed; "Create client" submitted the form natively
(a page reload that cleared what was typed) before its handler was attached.

## Decision

Enforced once, in the shared `static/app.js`, not per screen:

- a capturing `submit` listener cancels every native form submit, so a page's own handler is the
  only thing that can run;
- every action button in `<main>` starts disabled and is enabled when `App.ready` has finished
  the screen's loading (`html[data-ready]` is set then). Buttons a page already disables itself
  stay under the page's control; `filePicker` now waits for its `onchange` work too;
- one Playwright test stalls the API, types into every field, clicks every button and submits
  every form on every screen, and asserts: no reload, nothing typed lost, no request fired, and
  the screen comes alive once the API answers. It fails without the hardening (checked).

## Consequences

- A new screen gets the behaviour for free; a button that must be live before loading ends opts
  out by being disabled or enabled by the page itself.
- A permanently disabled static button must drop its `data-boot` mark, or loading would enable it.
