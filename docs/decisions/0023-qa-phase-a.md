# 0023 · QA phase A: create clients, one error parser, AI allowance shown up front

Status: accepted

## Context

A QA engineer validated build `a61db6e` and found: no way to create a client although Intake says
to (QA-01); a zero-byte upload showed "HTTP 422" in the banner while the report below said the
file was empty (QA-02); the architecture doc still said 2 GB and "host undecided" (QA-05); the AI
daily limit appeared only after submitting; and one headline number ("0 of 208 PII columns left
unmasked") could be read as a claim about names in free text, which the light profile recognises
less well.

## Decision

- **Create client** on Clients (analyst and above; code, name), values kept on failure, inline
  `role="alert"` error, linked and prefilled from Intake's sample-files card. The browser walk now
  starts with a brand-new client and finishes its first upload.
- **One error parser** (`App.explain`) for every form and upload: a reason plus the next action,
  announced with `role="alert"`. Table-tested in the browser walk.
- **Quota up front.** `GET /usage/ai` reports remaining calls and reset time; screens that can
  spend a call show it before submit. When exhausted the assistant shows a clearly labelled
  recorded example (generated from the committed evaluation replay and checked byte for byte by a
  test), and Mapping offers "Suggest without a model" (the existing heuristics signals).
- **Rehearsal allowance.** A private login `demo-rehearsal` (analyst; password from the optional
  secret `DEMO_REHEARSAL_PASSWORD`; not on the sign-in card, not on the Render host) has its own
  counters: 40 calls a day, 400 a month. It leaves visitors' counters alone but the provider token
  budgets still apply. The live UI walk uses its dedicated smoke users, never this login.
- **Guests can create clients, so that is capped**: 5 per guest login per day, then 429 with the
  reset time through the shared parser. The nightly reset already clears every claims row of the
  demo tenant, so guest-created clients disappear (tested). Client names and codes are escaped on
  every screen, in the letter (HTML, PDF) and in the assistant (tested, including in a browser).
- **Homepage**: "0 of 208" is labelled a column-level measure, with the free-text name measure
  (PERSON recall, light profile, held-out v2, read from `docs/deploy-profiles.md`) beside it.
- **Architecture doc** states Render, 512 MB, light profile, links `render.yaml` and the profile
  comparison, and labels planned infrastructure apart from what runs today (tested).

## Consequences

- The recorded example must be regenerated if the assistant's fact wording changes (its test
  fails otherwise).
- The name measure is parsed from a markdown table; the parser is tested and the home screen
  hides the tile if the table is missing rather than showing a wrong number.
- Limits are per login, so a determined visitor with several guest logins still shares the
  global caps; those remain the backstop.
