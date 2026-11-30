# 0020. Recurring feeds: carry the approved mapping, check the file, send only changes to a person

- Status: Accepted
- Date: 2026-11-30

## Context

After go-live a client sends a file every week. Phases 1 to 7 treat every file as a first
file: masking, Phase 5 mapping suggestions, an analyst's approvals, rules, sign-off. For a
file that looks like last week's that is wasted work, and work that trains people to click
"approve" without looking. The goal is the opposite: the unchanged parts of a recurring file
are handled by the platform, and a person is shown *only what changed*.

That also moves a control. Today every file, however routine, has a human on it. A file the
system accepts alone must earn that, and an organisation must be able to say no.

## Decision

### What counts as a recurring file

A file is recurring when its **client** already has an approved mapping version. The feed is
the client: we don't model several feeds per client (a client sending two extracts is two
clients in the data model today). The first file to go live fixes **mapping v1**. A later
version is made when a manager accepts a recurring file whose mappings changed, or signs off
a re-onboarding. A version stores, per column, the heading, its position, the mapped target
field (or none) and the **shapes** of its masked samples: `9-9-9` for a date written
2026-05-17, `$9,9.9` for an amount. Structure, never a value. Clients that went live before
this phase get a v1 from `python -m claims_onboarding.recurring backfill`.

### Schema drift against the approved mapping (`recurring/schema.py`, pure)

Each column of the new file is, relative to the version:

| Kind | Meaning | What happens |
|---|---|---|
| unchanged | same heading (case and spacing aside), overlapping shape | the approved mapping is **carried**: stored as approved with `sources.carried_from_version`, no model call |
| format changed | same heading, no shape in common | carried, **and the file is an exception**: the reviewer is asked to confirm the client's parse settings (date format, amount style) for that column before accepting |
| renamed | a new heading for a version column that is gone, paired by position and shape, or by a unique shape if the position moved | Phase 5 suggestion on that column only, then an analyst approves |
| added | no counterpart | Phase 5 suggestion on that column only |
| removed | a version column is absent | a reason; the rules will flag a missing required field |

An ambiguous rename (two candidates for two columns) is a removal plus an addition, never a
guess. A column replaced by an unrelated one counts once, so the share never exceeds 100%. If
**more than 30%** of the columns changed (configurable; exactly 30% is not), the file is a
**re-onboarding**: nothing is carried, an analyst runs the full Phase 5 flow, and the normal
go-live sign-off applies; its sign-off fixes the next version.

Carried mappings are approved by a per-tenant non-login user, `system:recurring`: the
database requires a named approver, and an audit entry per file (`claims.mapping.carried`)
records the version, the count and the fields, with `model_calls: 0`. Carried mappings are not
fed back into retrieval, so approvals aren't counted twice.

### Data drift against recent files (`recurring/drift.py`, pure)

Each file gets a **profile** when its rules run: rows, per mapped field the blank share and
distinct count, and how many rules failed. Counts only; no value is stored. A recurring file is
compared with the client's **last accepted files, up to 3 and at least 2** (both configurable;
fewer than the minimum means *no baseline* and the file is never auto-accepted). It is flagged
when: rows are outside 0.5x to 2x the baseline median; a field's blank share moved by more than
0.10; a low-cardinality field's distinct count is outside 0.5x to 2x (identifier-like fields
are skipped, their distinct count just follows the row count); or the share of failing rules
rose by more than 0.10. A file at 1.8x the rows and nothing else is accepted: the limit is a
limit. The numbers live in `recurring.yaml`.

### The flow, and the status machine change

Intake masks the file as before. For a recurring file the platform then carries, asks Phase 5
about the changed columns, and, if no column needs suggesting, runs the rules. When the rules
finish, `after_rules` decides:

- **No reasons and auto-accept allowed for the tenant**: the file moves to a new final status,
  **`accepted`**, by `system:recurring`, audited with the check summary. No human step.
- **Anything else**: the file stays at its normal status and is an **exception** with its
  reasons listed (schema, drift, blockers, no baseline, or "ready to accept; auto-accept is off
  for this tenant"). Blocker failures take the existing letter route back to the client.

`accepted` is the recurring counterpart of `live` and is a separate status because `live` means
"the client's first file was signed off". The only edge into it is `rules_run -> accepted`, and
only the recurring accept path may take it (like the letter-only and sign-off-only edges), so
the plain transition endpoint refuses it. HubSpot maps it to the Live stage: the deal stays Live
and only the counts update.

**Four-eyes for anything a person approves.** An analyst approves the changed mappings; a
**manager** accepts the exception, and never someone who approved one of that file's mappings.
A note saying what was checked is required whenever there is a real reason; a format change also
needs the reviewer to confirm the client's parse settings. A file with failed blocker rules
can't be accepted (it goes back to the client), and a re-onboarding can't be accepted (it goes
through sign-off).

**Auto-accept is default-off per tenant**, like HubSpot: only the tenants listed in
`RECURRING_AUTO_ACCEPT_TENANTS` (comma-separated slugs) get it. Elsewhere a clean file waits as
"ready to accept". The compose and Render demos enable it for the `demo` tenant.

### Oversight

- **Exceptions screen** (`/ui/exceptions`, any signed-in role; managers see the accept form):
  each waiting file with its reasons and what to do next, the client's current parse settings
  when a format changed, and **Recently auto-accepted** (last 7 days) so what passed unseen can
  be looked at. `GET /recurring/exceptions`, `GET /recurring/auto-accepted`,
  `GET /files/{id}/recurring`, `POST /files/{id}/accept`.
- **Slack**: a `file.exception` event (counts per reason kind, the client code, the link;
  never a heading or a value) once per new reason kind, and a daily `recurring.digest` event
  (auto-accepted, exceptions by reason, re-onboardings) from
  `python -m claims_onboarding.recurring digest`, which a scheduler runs.
- **The assistant** does not get a recurring-exceptions intent in this phase: a sixth intent
  changes the routing prompt, which under ADR 0019 would mean re-running the live evaluation and
  turning the held-out set into a tuned one. The no-model endpoint above is the interim; the
  intent is a follow-up with a fresh held-out set.

### Evaluation

Ten clients' week 2 (each already contains a renamed and a new column, and planted row errors)
and eight new frozen files for three clients on the week-2 schema, each with an answer key:
three clean files for three different clients, one near-limit file (rows x1.8, nothing else) and
four with one planted change (a rename, a new column, a date-format change, a row spike). Each
is judged alone, in a savepoint, against a baseline of two accepted files. No model is called;
Phase 5 runs against a recorder that always fails so its non-model signals answer and the
recorded prompts show which columns *would* be sent. Results:
[`products/claims-onboarding/docs/recurring-results.md`](../../products/claims-onboarding/docs/recurring-results.md),
replayed by a test.

## Consequences

- **Less manual work for the common case.** A clean file needs no decision and shows up in
  "Recently auto-accepted". A file with changes shows a person only the changed columns, and
  a model is only ever sent those.
- **A real control moves.** A person no longer sees every file. The guard rails are: default-off
  per tenant, every check must pass, a baseline of at least two accepted files, an audit row per
  auto-accept, a visible list of them, and a digest. Turning it on is a decision of the tenant,
  not a default.
- **Mapping versions are only ever added.** Rolling a version back means making a new one.
- **The model call for changed columns happens inside the intake request** (an upload, or a
  watch-folder poll). It is one small call for the changed columns only, and if it fails or a
  usage cap refuses it the file is kept, stays masked and gets a `suggestions_unavailable` reason,
  so nothing is lost; but an upload of a changed file is slower than one of an unchanged file.
- **System actors in the audit log.** `system:recurring` appears as the approver of carried
  mappings and the accepter of auto-accepted files; it can't log in.

## Limits

- **A column that keeps its heading and its shape but changes meaning** (say `Amount` was billed
  and is now paid) is not a schema change; only the data-drift checks can notice it, and only if
  the counts move enough to cross a limit.
- **Shapes can't tell day-first from month-first dates** when the separators match
  (03/04/2026), so that swap is invisible to the schema checks; the rules' date check and the
  parse-settings confirmation are what catch it.
- **The distinct-count check skips high-cardinality fields**, and blank-share and distinct
  counts are compared per field, not jointly: a coordinated change that keeps each count in range
  passes.
- **The evaluation is synthetic and the changes were planted by the person who wrote the
  checks.** 100% detection says the checks do what they were designed to; it doesn't say they
  find changes nobody thought of. There are three clean files and one near-limit file, so the
  clean-file rate has a wide uncertainty.
- **Feed = client.** A client with two independent extracts, or a feed that legitimately
  alternates between two layouts, would be flagged every time.
- **Auto-accept means unseen by a person at the time.** The Recently auto-accepted list and the
  digest make it reviewable, not reviewed.
