# 0021. A guest manager, and a showcase where every number has a source

- Status: Accepted
- Date: 2026-11-30

## Context

Phase 9 is for a reader who has two minutes: a recruiter or hiring manager. Two things stood in
the way.

1. **The best part of the demo was private.** Sign-off, letter approval and accepting a
   recurring exception are manager decisions, and the only manager login was `demo-admin`,
   which ADR 0008 keeps off the sign-in card on purpose: in this platform "admin" can create
   users, add watch-folder sources with credentials and manage webhook subscribers. So a guest
   could never finish the story; the video had to.
2. **Numbers drift.** A README that says "97%" because someone typed it in 2026-11 is a claim
   with no owner. A portfolio that shows evaluation numbers should be able to prove, for each
   one, which committed document it came from, and break the build when they disagree.

## Decision

### A `manager` role between analyst and admin

`Role.MANAGER` (rank 3; admin is now 4). A manager can do the business decisions and nothing
administrative:

| | viewer | analyst | **manager** | admin |
|---|---|---|---|---|
| read everything | yes | yes | yes | yes |
| upload, map, run rules, draft letters | | yes | yes | yes |
| **sign off go-live, approve letters, accept recurring exceptions** | | | **yes** | yes |
| create users and tenants, add watch-folder sources, manage webhook subscribers | | | **no** | yes |

The three decisions use the same four-eyes rules as before (a manager can't sign off a file whose
mappings they approved, or approve a letter they wrote). Sources and subscribers move from
"manager" to "admin" in the API (`Manager` and `Admin` dependencies in `api.py`), so before this
change a manager could add a source, and after it only an admin can. The Postgres enum gets the
value in migration `0003`; it only adds, so old rows are unaffected.

`demo-manager` is a **guest** in the synthetic `demo` tenant, on the sign-in card with the other
three. It is created only when `DEMO_MANAGER_PASSWORD` is set, so an older deployment keeps
working without it. Everything that protects the demo applies to it unchanged: usage caps (15 AI
calls per guest per day, 60 a day and 1,500 a month overall), the nightly reset (which also
restores its password and role) and the audit log. `demo-admin` stays private.

Because analyst and manager are different guests, the four-eyes rule can be seen working: sign in
as `demo-analyst`, approve mappings, then try to sign off as the analyst (refused) and as
`demo-manager` (allowed).

### One registry for every result

`claims_onboarding.showcase.results` computes each headline number from the committed results
documents and attaches the path of the document it came from. The README, the case study and the
demo script embed a generated table plus inline `<!--r:key-->value<!--/r-->` markers;
`scripts/render_results.py --write` fills them and a test fails if any differs from the registry.
The metrics screen shows the same registry beside live counts from the database, so nothing on it
is typed by hand. The two kinds of number are kept visibly apart: **live** (counted now, counts
only) and **evaluation** (from a document, with its link).

### Estimated paid cost, labelled as an estimate

The demo runs on free tiers, and the gateway has no price for them, so the recorded cost is empty
(shown as "no price recorded", never as $0 saved). To say what the work would cost on a paid
plan, `docs/prices.json` holds the list price per 1M input and output tokens for the two models,
with the source URL and the date it was read. Estimates are those tokens times those prices, and
are labelled **estimate** wherever they appear: per file (tokens per file from the mapping
evaluation) and per 1,000 rows (that figure spread over the mean row count of the frozen recurring
files). On the dashboard they are the live token totals averaged over the files processed.

### The demo story, rebuilt on every deploy

`seed_walkthrough.py --reset` now also builds client 7 (Bluewater Benefits): onboarded and live,
a second accepted file, one clean file the system accepted on its own and one file with a new
column waiting as an exception. It uses the Phase 8 evaluation world, whose model is a recorder
that always fails, so seeding calls no model and spends none of the demo's caps. A redeploy runs
`--reset` (the data is synthetic and reset nightly anyway), then `recurring backfill`, then a
read-only walk of the story on the live URL. A separate workflow runs the write walk
(`scripts/smoke_story.py --full`) on request and reseeds afterwards.

## Consequences

- A visitor can finish the story alone: upload a sample file, see it masked, resubmit, sign off
  as the guest manager, accept an exception, watch a clean file accepted by the system.
- **Public write access, bounded.** A guest manager can change the demo's synthetic data and can
  spend (capped) AI calls. It can't reach users, sources, secrets or subscribers, can't see the
  admin's password, and everything resets nightly. The residual risk is vandalism of the demo
  between resets and use of the free-tier quota, which the caps and the reset already bound.
- **A role-enum change touches the shared platform**, not only this product. Any other product
  that lists roles by name needs the new one; none does today.
- Documents that embed results can't be edited by hand in those blocks; change the source doc and
  re-run `render_results.py --write`.
- The registry reads the guardrails PII recall from a markdown table, because that report has no
  JSON twin. A change to that table's shape fails the parser's test instead of silently
  mis-reading it.

## Limits

- The estimate uses list prices read on the date shown. One of the two (Groq) was read from
  trackers that cite its page, not from Groq's own page, and the table says so. The mapping
  estimate covers the mapping call only; rule suggestions and the assistant are not in the
  per-file figure.
- Time from intake to ready is counted from the audit log, which keeps seven days, and the seeded
  files finish in seconds: it measures the platform's own time, not a client's wait. The "two to
  six weeks per client" in the case study is the problem statement's assumption, not a measurement
  made here, and is kept out of the results table.
- The held-out sets and the detectors have the same author. That doesn't make the numbers wrong,
  but it is why they are described as evidence the checks work as designed, not as a guarantee
  about data nobody anticipated.
