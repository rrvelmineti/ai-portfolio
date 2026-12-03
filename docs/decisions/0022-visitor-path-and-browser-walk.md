# 0022. A visitor can finish the story: automatic status moves, honest errors, a browser walk

- Status: Accepted
- Date: 2026-11-30

## Context

The API smoke walk (ADR 0021) passed while a person clicking through the live demo got stuck
in fourteen places. The API walk pressed buttons the screens never had (a status move from
`received` to `masked`, or to `ready_for_signoff`), forgot the "this replaces" link that makes
the resubmission comparison work, and never read a response's error. Four of the fourteen were
dead ends: no way to move a file on, a Rules button that did nothing from a deep link, a
recurring exception that couldn't be finished, and a letter blocked because it said "Friday".

## Decision

### Status moves nobody should have to press are made by the system

A non-login `system:workflow` user moves a file through the normal guarded `transition`, with
the usual audit row and a reason that starts "automatic":

| Move | When |
|---|---|
| `received -> masked` | intake made the privacy report (upload and watch folder; not the seed or evaluations, which script every step) |
| `masked`/`mapped -> under_review` | every column has a decision: an approved mapping (a target, or "unmapped") or only rejected ones. A column with a suggestion still waiting, or no mapping (an abstention), keeps the file where it is |
| `rules_run -> ready_for_signoff` | the rules ran with no blocker failure; not for a recurring file, whose way on is the recurring accept path |

For a recurring file only its **changed** columns need a decision: an unchanged column the
approved mapping left unmapped has nothing to settle. The letter, sign-off and accept edges are
untouched, and the system user approves no mapping, so four-eyes is unchanged. The manual
transition endpoint stays (an analyst can still move a file, and the guards still apply).

A masked file with no mappings can be re-parsed (it is masked again and audited); once a column
has a mapping it can't, because the columns would change under it.

### A recurring exception can be finished from its screen

- Suggestions on a recurring file cover only its renamed and new columns. Before, they covered
  every column and failed with a 409 on the first carried one.
- The suggestions view works with no suggestion run and marks each carried column "carried from
  mapping vN".
- The Exceptions card shows the path (settle the changed columns, run the rules, a manager
  accepts) with a button for each analyst step and a plain message when the model couldn't be
  reached. "13 of 17 carried, 1 changed" now adds up: the other 3 are unchanged columns the
  approved mapping leaves out of the standard layout (checked against the seeded data:
  16 unchanged − 13 carried = 3).

### Letters: a deadline is not a date of birth

A date-and-time hit that is only a weekday, a month name or a relative deadline ("by Friday",
"next week", "within 5 business days") is no longer counted as personal data. A month with a
day, `3/4/2026`, `2026-05-17`, an ordinal or a year still is, and so is every other kind of
personal data. The allow-list is a closed vocabulary: anything outside it stays blocked.

### Errors are never silent, and slow answers can't overwrite fast ones

Every failed action shows an alert on every screen (`App.api` does it for any non-GET), the file
dropdowns refresh after each successful action, and each screen that loads a file drops a
response for a file the visitor has already left. Two of those races were real: Intake's first
report overwrote an upload's, and Mapping's previous file re-disabled the Suggest button.

Approvals teach retrieval by embedding the column. When the embedding provider is rate limited
the approval used to fail with an HTTP 500; learning is an optimisation, so it is now skipped
with an audit row (`claims.mapping.learning_skipped`) and the decision stands.

### The assistant: display only

Status names and rule names are shown as the labels people see on the screens, and every
blocking fact is on screen (one the wording left out is added, a note says when a line covers
more than one). The facts the model sees are **unchanged**, so the cached evaluation still
replays and the held-out set stays held out. The "9 blockers, 8 listed" case was 8 failing
rules plus one blocking "the letter was approved and the client hasn't resubmitted" fact.

### A browser walk, in CI and after every deploy

`tests/test_ui_e2e.py` drives Chromium through the whole story as an analyst then a manager,
and every screen at 375px. In CI it serves the app in-process on its own database (no model
keys: the non-model path must read cleanly). After a successful deploy, `ui-walk.yml` runs it
against the live URL as `smoke-analyst`, `smoke-reviewer` and `smoke-manager`: created for the
run with fresh random passwords (no new secret), not on the sign-in card (so guests' daily AI
caps are untouched), and removed by the reset that ends every run. A failure opens a GitHub
issue and never rolls a deploy back. (Since ADR 0033 the walk runs in a tenant of its own, `walk`,
so visitors cannot disturb it and it never resets the public demo.)

## Consequences

- A visitor can go from an upload to a signed-off file, a letter and an accepted exception
  with no button the screens don't have.
- A file's status can change without a person pressing anything; the audit log says it was the
  system and why. Reviewers who relied on "an analyst moved it to under review" now see
  `system:workflow` there.
- The browser test costs about 20 s in CI and a Chromium install; on the live site it uses a
  handful of model calls from the smoke users' caps, and the global daily and monthly caps are
  shared with visitors.

## Limits

- The browser walk follows one path. It doesn't cover rejection and send-back, the watch folder,
  the rule builder or the assistant's answers.
- On a live run the model decides what it suggests; the walk settles every column whatever it
  said, so it proves the screens work, not that the suggestions are right (the evaluations do
  that).
- The time phrases are matched on the detector's span. A phrase it flags in some other
  shape stays blocked until added to the list.
