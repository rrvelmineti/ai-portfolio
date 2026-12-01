# 0026 · Browser security, sessions, accessibility and browser engines

Status: accepted

## Context

A QA review of the UI found: a CSP that allowed `'unsafe-inline'` and applied only to HTML (API
responses carried nothing), no HSTS or related headers, a bearer token that expired after 15
minutes with no renewal (a visitor active for 16 minutes was signed out mid-task), no automated
accessibility or cross-browser check, and nothing stopping an API change from silently breaking a
screen.

## Decision

**1. Strict CSP and security headers on every response.** Every screen's script is an external file
under `/ui/static` (no inline script, no `style=` attribute, no inline event handlers; bar widths
are set through the DOM). One ASGI middleware, added last so it covers error responses too, sets:
`Content-Security-Policy` (screens: `default-src 'none'; script-src 'self'; style-src 'self';
connect-src 'self'; img-src 'self' data:; form-action 'self'; frame-ancestors 'none';
object-src 'none'; base-uri 'self'`; API: `default-src 'none'; frame-ancestors 'none'`),
`Strict-Transport-Security: max-age=31536000` (no preload: we do not own the parent domain),
`X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin` and a
restrictive `Permissions-Policy`. Render's edge adds none of these for a Docker web service (its
`headers` setting is for static sites), so the app sends them all. The issue letter's HTML download
keeps its own CSP (a document with an inline stylesheet and no scripts). `/docs` and `/redoc` are
off on the hosted demo (`APP_ENV=demo`: they need CDN scripts) and on locally, without a CSP; the
API reference is the committed `docs/openapi.json`, kept in step by a test.
Checked three ways: an in-process test of every screen, every GET route and error responses; the
browser walk, which fails on any CSP violation (console and `securitypolicyviolation`); and a
post-deploy check of what arrives through the edge (`scripts/check_headers.py`).

**2. Token storage: keep `sessionStorage`, make the session sliding.**

*Threat model.* Assets: bearer tokens for synthetic data. Threats: (a) script running in the page
reads the token (XSS); (b) theft from a shared machine; (c) CSRF (relevant only to cookies); (d) a
token that lives too long.

| | A. HttpOnly + Secure + SameSite=Strict cookie, with CSRF protection | B. `sessionStorage` + strict CSP + short, sliding session (chosen) |
|---|---|---|
| Token theft by script | Not possible (HttpOnly) | Possible only if script runs; the strict CSP and tested escaping remove the main route |
| CSRF | New risk: needs a token on every write | Not applicable (no ambient credential) |
| Shared machine | Cookie persists until expiry or logout | Gone when the tab closes; idle and absolute limits |
| Cost | Changes login, logout and every client of the shared auth platform; non-browser clients stay on bearer tokens (two paths) | UI plus one renewal endpoint |

Decision: B now. **A is required before any real data** (see ADR 0025). The session is sliding:
the UI renews the 15-minute access token while the person is active (`POST /auth/renew`, which
exchanges a valid token for a fresh one and re-checks the account, so a disabled user stops at the
next renewal). Limits: **15 minutes idle** (warning with `role="alert"` at 14 minutes, token
cleared at 15) and **60 minutes absolute** from the login (the token's `auth_time` is carried
through renewals and caps every expiry; a renewal after 60 minutes is refused by the server, so a
modified client cannot extend it). Activity is a click, key press, touch or the tab returning;
background timers do not count. Tested: renewal, idle expiry and absolute expiry in the browser on
a fake clock, and renewal, the cap and refusal at the limit on the server.

**3. Accessibility.** axe-core runs on every screen (signed in and out) and fails the build on
serious or critical issues (contrast and labels included); a test checks keyboard reachability,
visible focus and reading order; another checks reflow at 200 % and 400 % zoom. `docs/accessibility.md`
holds a 10-minute NVDA checklist for upload, mapping approval and letter approval. First run found
unnamed target-field selects, scroll boxes without keyboard access and header overflow at 320 px;
all fixed.

**4. Browser engines.** The visitor walk and the other browser tests run on Chromium in the main
suite and on Firefox and WebKit in a separate CI job. The post-deploy live walk stays on Chromium.

**5. Contract tests.** The response shapes the screens consume (files, clients, intake and a
rejected upload, privacy report, suggestions, rule results, rules, letter, exceptions, usage and the
shell's `me`) are frozen under `tests/contracts/`. Real responses from the seeded story, for every
file at every stage, are checked against them; extra fields are allowed, a missing field or a
changed type fails. A key must still be read by a screen, and every API path a screen calls must
have a contract, so a contract cannot go stale either way.

## Consequences

- A new screen script must be an external file and carry no inline style; the tests fail otherwise.
- Changing what a screen relies on means editing its contract (`UPDATE_CONTRACTS=1`, reviewed).
- Sliding sessions add one audit row per renewal (at most every few minutes per active user).
- Until A is built the token is readable by script: the CSP, escaping tests and short limits are the
  mitigations, and this ADR is the reminder that they are not enough for real data.
