# Changelog

All notable changes to this project are documented here.
Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Figure grounding and the Rewards guardrails (ADR 0036)
- `core/guardrails/figures.py`: extracts money, percent, points and cents figures from an answer and checks
  each against the tool results (or the user's own question). Numeric comparison, kind must match, nothing
  derived. Tool numbers count by key name (`*_usd`, `*_pct`, `*points*`, `*cents*`) or by a unit in a string.
- `policies/rewards-advisor.yaml`: tools `best_card`, `optimise_wallet`, `card_details`; refusals for investing,
  debt, credit-approval odds and tax advice (input side); "which card should I apply for" stays in scope.
- Tests: typed card numbers masked (Visa, Mastercard, Amex test numbers), refusals before any model call, the
  tool allowlist, links blocked, and the shared injection corpus run through Rewards' guard (28 of 28 chat
  attacks blocked; no benign question refused).
- Near-miss corpus (`eval/rewards/near_miss.jsonl`): 10 of 10 questions that must be answered (tax bill, insurance
  premiums, 0% balance-transfer offers, foreign transaction fees...) and 8 of 8 that must be refused (move debt to a
  balance-transfer card, lower my tax, approval odds...), reported in `products/rewards-advisor/docs/guardrails-results.md`.

### Gateway tool calling, with a restart-on-failure loop (ADR 0035)
- `core/gateway`: `complete(..., tools=, tool_choice=, only_providers=)`; new `ToolSpec`, `ToolCall`, `role="tool"`
  messages and `CompletionResult.tool_calls`. Gemini and Groq both go through the shared OpenAI-compatible
  helper; Gemini's thought signatures are kept as opaque extras and echoed only to the provider that made them.
  Anthropic and Bedrock refuse tools (their entries are skipped).
- A conversation holding tool calls is pinned to the provider that made them. `run_tool_loop` runs a whole
  question on one provider and, if it fails in any round, restarts the question from the start on the next one;
  tool arguments are checked against their JSON Schema with one corrective retry, then the attempt is dropped.
  `LoopStats` counts attempts, restarts, corrective retries, rounds, tokens, cost and latency per provider.
- `RecordingProvider` / `ReplayProvider` record real responses and replay them with no key or network; a request
  that was not recorded fails loudly. The guardrails guard keeps tool fields when it masks a message.

### A smarter path gate: dependency files count only when the image's requirements change (ADR 0034)
- `scripts/path_gate.py` reads `uv.lock` at both commits (standard library only) and compares the resolved
  third-party packages in a product's install closure. `requirements:` lines in the paths files make `uv.lock`
  and `pyproject.toml` count for a *deploy* only then; the `ci` lists still count them whole. An unreadable
  lockfile fails open. Claims: `ai-portfolio` + the image's groups; Rewards: `rewards-advisor`.
- A Rewards-only dependency (SciPy) now skips the Claims deploy; a package Claims installs still triggers it.
  On the real lockfile, phase 1b leaves the Claims closure at 121 packages and adds `numpy` and `scipy` to Rewards'.

### The UI walk gets its own tenant; a flaky HubSpot test fixed (ADR 0033, issue #66)
- `ui-walk.yml` builds the walkthrough story in a tenant of its own (`walk`), signs in as `walk/smoke-...`, and
  always cleans only that tenant. Public guests (`demo/...`) cannot see or change it, and the walk no longer
  resets or reseeds the public demo. `DEMO_TENANT_SLUG` (default `demo`, validated) points the seed, story,
  smoke-user and reset scripts at another tenant; Claims' `DEMO_TENANT` now comes from core.
- Tests: two real tenants at the API (a guest sees none of the walk's files and gets 404 acting on them), the
  workflow's isolation checked statically, the slug override and its validation.
- `test_crm.py::test_only_the_named_tenant_syncs_and_same_codes_never_mix` compared a bare `222` substring
  against request bodies that hold random tenant slugs; it now compares the `claims_row_count` field's values.

### Rewards Advisor phase 1b: the wallet optimiser (ADR 0032)
- `rewards_advisor.wallet`: which cards to carry and which card for each kind of spending, ported from the old
  MILP. The solver only searches; the engine decides every number (shared `eligible_rules`, `earning_segments`,
  and a replay through `annual_portions`). `POST /v1/wallet` and `/v1/wallet/curve`; every response carries the
  even-spend assumption. SciPy is a runtime dependency imported lazily (the API starts without it).
- Golden: the old README sample ($454; $483 / $634 / $737 / $761) plus five hand-worked scenarios; a property
  test that the solver and engine agree on random spending; the five old tests that were waiting are ported.
- CI: the Rewards image smoke test runs one optimisation and fails above 400 MB peak RSS (measured 172 MB).
- `docs/plan.md`: Phase 4 reads real monthly spend from statements.

### Rewards Advisor phase 1: the rules engine (ADRs 0030, 0031)
- `rewards_advisor.rules`: `reward_for`, `best_card`, `annual_net`; `Decimal` money; caps by month, quarter or
  year counted by replay; shared caps, rotating quarters, choose-one categories, channels, merchants, points
  at a fixed cents-per-point; typed warnings for every assumption; unverified terms left out by default.
- 25 popular US cards as JSON (`rewards_advisor/data/cards/`), each with its issuer source URL, the date
  checked, a status and an evidence level (`page` or `excerpt`) on every term. All 140 terms were read from
  search excerpts; 119 are verified because a second issuer source agrees, 9 are valuation policy, 12 are
  unverified. `open_to_new_applicants` per card: a closed card is left out of `best_card` unless the user
  holds it.
- 52 hand-computed golden scenarios (`eval/golden.jsonl`) with the arithmetic; 52 of 52 pass; results page
  `products/rewards-advisor/docs/rules-results.md` kept current by a test.
- The old optimiser's maths, a hand-checked $325 case and the README sample are ported; its wallet optimiser
  is the next phase.

### Rewards Advisor phase 0: its own deploy unit (ADR 0029)
- `products/rewards-advisor/`: FastAPI skeleton (`/healthz`, `/readyz`, `/metrics`), `REWARDS_` settings
  (never a bare `DATABASE_URL`), its own `Dockerfile` (core and this product only), second Render Blueprint
  (`products/rewards-advisor/render.yaml`, custom Blueprint Path), `deploy-rewards` branch,
  `rewards-deploy.yml` (group `demo-database-rewards`, inert until `REWARDS_DEPLOY_ENABLED`), own path
  lists (`products/rewards-advisor/paths.txt`), own CI job and coverage gate, deploy steps in
  `products/rewards-advisor/docs/deploy.md`.
- `scripts/check_import_boundaries.py`: products import only core, core imports no product; first step of the
  `lint` job and a pre-commit hook.
- Claims untouched: renames and script moves deferred (docs/plan.md). The first merge redeploys Claims once
  (lock, pyproject and CI files change); the image contents are unchanged.

### READMEs in plain first-person wording
- Root README and the products, Query Desk, Rewards Advisor and Meal Vision READMEs reworded in the first person.
  Wording only: every number, link, command and the generated results block (and its markers) are unchanged,
  checked by script. `products/claims-onboarding/README.md` is left as it is, because it is a claims deploy path.

### Repository housekeeping: rename links and Query Desk current state
- Links to the old optimiser repository now use its corrected name `card-rewards-optimizer`
  (`rrvelmineti/credit-card-rewars-optimizer` redirects after the rename).
- `products/query-desk/docs/current-state.md`: the CSV review and grounded-guidance code that lives in
  `rrvelmineti/claims-onboarding-platform` under the "Query Desk" name, what was verified (34 tests pass, no live
  model call, no hosted demo recorded), what the product can reuse and what it drops. Docs only; no code copied.
  The old repository's README now points here.
- Docs only; outside every claims `[deploy]` path.

### Career docs
- `docs/career/target-roles.md` and `docs/career/skills-map.md`: five target roles and a skills table tied to what is
  built in the repo, with planned items marked and a gaps list. Docs only; outside every claims path list.

### Sign-in card: guest cards
- The guest table (long passwords squeezing the buttons so "Use" wrapped letter by letter) is replaced by
  one card per guest: role, one line on what it does, and a full-width "Sign in as Analyst" button that
  fills the form and signs in. Passwords are no longer shown (they stay in the page script). Buttons never
  wrap, fit at 320 px, keep a visible focus ring; a Playwright test checks 320/768/1280 px and axe.

### Rewards Advisor: current state of the existing app
- `products/rewards-advisor/docs/current-state.md`: the old Streamlit optimiser
  (`rrvelmineti/card-rewards-optimizer`, renamed from the misspelled `credit-card-rewars-optimizer`), what was verified (10 tests pass, README sample reproduces),
  what Spec 3 ports and what it drops. Docs only; no code copied.

### Path-gated CI and deploy (ADR 0028)
- A docs-only or other-product merge no longer redeploys or reseeds the live demo: `deploy.yml` compares with
  the last deployed commit and deploys only for claims, core, the image or the deploy chain
  (`.github/claims-paths.txt`, `scripts/path_gate.py`). `dry_run` input to print the decision.
- `ui-walk.yml` walks only after a deploy job that really succeeded.
- `ci.yml`: always-on `lint` job; the claims test matrix, Firefox/WebKit and the image build run when the
  claims paths change (core always); Terraform only for `infra/**`.
- `docs/plan.md`: "Before product 2" isolation plan.

### QA phase C2: integrations, recovery, audit, load (ADR 0027)
- **Audit hash chain** (backlog #15): per-tenant chains kept by a trigger, a head and a retention anchor,
  `verify` command and superadmin endpoint, nightly `Audit verify` workflow publishing each chain's head
  as an artifact. Tests for edits, deletions, prune, concurrency and a consistent forgery.
- **File-key rotation:** `python -m claims_onboarding.ingestion rewrap [--dry-run | --check]`.
- **Delivery:** found and fixed a race where two workers sent one event twice (row lock plus a five-minute
  lease); the reference receiver acts once per `X-Claims-Delivery`; outage and recovery tests against a real
  HTTP receiver; `docs/recovery-drill.md` (a recorded run).
- **Integration checks** workflow (signed webhooks, Slack if configured, GitHub dispatch with the built-in
  token, HubSpot idempotence) and `docs/integration-checks.md`.
- **Neon restore check** workflow and `docs/backup-and-restore.md`.
- **Load test** (locust, local stack): 20 users, 10 minutes, 0 failures, read p95 25 ms.
- Runbook sections 7-10 (rotate the key, audit verification fails, restore, stuck webhooks).

### Fixed: a late session renewal could bring back a cleared token
- A renewal still in flight when the idle limit signed the visitor out could write its token back
  (and a late 401 could replace the idle notice). The answer is now ignored unless the session it
  was sent for still exists. Found when the idle-timeout browser test failed once on CI. A
  deterministic browser test holds the renewal, ends the session, releases a good answer and a 401,
  and asserts no token comes back and the idle notice stays (it fails without the guard).

### QA phase C1: browser security, accessibility, browser engines (ADR 0026)
- **Strict CSP, no `'unsafe-inline'`:** every screen's script is an external file, no inline style;
  one middleware sends the CSP, HSTS, `nosniff`, a referrer policy and a permissions policy on every
  response (API and errors included). `/docs` and `/redoc` are off on the hosted demo. Tests for
  every screen and API route; the browser walk fails on any CSP violation; a post-deploy check
  (`scripts/check_headers.py`) asserts the headers through Render's edge.
- **Sliding session:** `POST /auth/renew`, renewed on activity; 15-minute idle timeout (alert at
  1 minute), 60-minute absolute limit enforced server-side. Token storage stays `sessionStorage`
  (decision and threat model in ADR 0026; HttpOnly cookies required before real data).
- **API reference:** `docs/openapi.json` (generated, drift test, linked from the README).
- **Accessibility:** axe-core (dev dependency `axe-playwright-python`) on every screen, focus order,
  and 200 %/400 % reflow, with the fixes found; `docs/accessibility.md` has an NVDA checklist.
- **Browser engines:** the browser tests run on Firefox and WebKit in CI (Chromium in the suite).
- **Contract tests** freeze the response shapes the screens consume.

### QA phase B: privacy and test reliability (ADR 0025)
- **Independent name evidence:** a frozen sample of a public Apache-2.0 synthetic PII dataset
  (`eval/independent_names`, with licence and manifest) scored for full-name recall and false
  positives: full 84.0 % / 12.7 %, light 70.8 % / 25.3 %. A partly masked name is a miss.
- **`SENSITIVE_DATA_MODE`** refuses real data unless the score meets recall ≥ 95 % and false
  positives ≤ 5 % **and** a BAA is attested; today both profiles are refused.
- **Light profile minimisation:** free-text sample values never reach a model (headings only);
  staff free text (sign-off reasons) is withheld from the assistant's facts.
- **Letters:** verified template wording is scanned separately from analyst edits and inserted
  data (clean letters for clients with short codes like C3 no longer flag a person).
- **Never silent:** a mapping run records whether the model was called and why not (cap reached,
  cache hit, profile off, provider down, screen failed); logged, and shown on Exceptions with the
  manual path; a cap during a recurring file says when it resets.
- **Test reliability:** the suite no longer inherits deployment settings (the cause of the two
  recurring tests' zero gateway calls with `MAPPING_EMBEDDER=gemini`); the recording gateway
  fails `embed` like an outage.
- **Homepage:** the free-text name tile now shows the independent-set result for the live profile
  (light: 70.8 % fully masked, 25.3 % of clean documents falsely flagged); the held-out figure
  stays on Metrics.
- **CI:** the full suite runs on both the full and light profiles (matrix).

### Hardening: early input is safe on every screen (ADR 0024)
- Forms never submit natively; every action button starts disabled and is enabled when its screen
  has finished loading. Clients wires its create form before the list loads.
- A Playwright test stalls the API and hits every screen early: no reload, no lost input, no
  action fired.

### QA phase A: create clients, one error parser, AI allowance up front (ADR 0023)
- **Clients: create a client** (analyst+; code, name) with values kept on failure, an inline
  alert, and a prefilled link from Intake's sample-files card. Guest logins: 5 new clients a day,
  then 429 with the reset time. The nightly reset removes guest-created clients (tested).
- **One error parser** for every form and upload: the real reason plus the next action, with
  `role="alert"` (a zero-byte CSV now says "choose a file that isn't empty").
- **AI quota before submit**: `GET /usage/ai`; remaining calls and reset time on the assistant,
  mapping, rules and exceptions screens. Exhausted: the assistant shows a labelled recorded
  example (`GET /assistant/example`), Mapping offers "Suggest without a model".
- **Rehearsal login** `demo-rehearsal` (optional secret `DEMO_REHEARSAL_PASSWORD`; 40/day,
  400/month; not on the sign-in card).
- **Homepage**: "PII columns left unmasked" is labelled column-level, with the free-text name
  recall (light profile) beside it; the registry, README and case study carry both.
- **Docs**: architecture says Render, 512 MB, light profile and separates planned AWS from what
  runs today.
- **Tests**: browser walk starts with a brand-new client and covers the parser, the zero-byte
  banner and HTML/script escaping on every screen and in the assistant.

### Fixed and added: a visitor can finish the story (ADR 0022)
- **Automatic, audited status moves** by a non-login `system:workflow` user: `received -> masked`
  when intake made the privacy report, `masked`/`mapped -> under_review` when every column has a
  decision, `rules_run -> ready_for_signoff` with no blocker failure (not for recurring files). A
  masked file with no mappings can be re-parsed. Letter, sign-off and accept gates unchanged.
- **Upload "This replaces"** (defaults to the client's latest `issues_sent` file) so the
  resubmission comparison works from the screen.
- **Recurring exceptions can be finished from their screen**: suggestions only for changed
  columns, carried columns shown as carried, a three-step path with Suggest and Run rules, plain
  wording when the model is unavailable, and "13 carried, 1 changed, 3 not in the standard layout".
- **Letters** accept weekday, month and relative-deadline wording ("by Friday"); explicit dates
  and other personal data are still blocked.
- **Errors are never silent** on any screen; file dropdowns refresh after each action; stale
  responses no longer overwrite newer ones (Intake, Mapping, Rules, Sign-off); an approval no
  longer fails with a 500 when the embedding provider is rate limited.
- **Screens**: signed-out Home shows the pitch and results (public `/ui/summary`), "on suggestions;
  X% left for a person", Exceptions and Metrics cards; sign-in card wording and walkthrough link;
  Clients shows each client's newest file; assistant shows human status labels and every blocker;
  readable rule wording; Metrics hides a meaningless 0.0 s and says "top 5 of N"; nothing runs off
  a 375px screen.
- **A browser test** (Playwright) clicks the whole visitor story in CI and, via `ui-walk.yml`,
  on the live demo after every deploy with dedicated smoke users; a failure opens an issue and
  never rolls back.

### Added — Showcase (Spec 1 Phase 9; ADR 0021)
- **A `manager` role** between analyst and admin (migration `0003`, rank 3; admin is 4). A manager
  signs off go-live, approves letters and accepts recurring exceptions; creating sources and
  webhook subscribers moves to admin. `demo-manager` is a public guest in the synthetic tenant
  (optional `DEMO_MANAGER_PASSWORD`); `demo-admin` stays private. Caps and the nightly reset apply.
- **Metrics screen** `/ui/metrics` (`GET /stats`, viewer and up): live counts (files, intake to
  ready, auto-accept rate, exceptions by reason, rule failures, AI calls, latency, cost) beside the
  evaluation results, each linked to its committed document. Counts only.
- **Results registry** (`claims_onboarding.showcase.results`): every headline number defined once with its
  source. `scripts/render_results.py --write` fills the README, case study and demo script; a test
  fails if they differ from the committed docs.
- **Price table** `docs/prices.json` and **estimated cost at paid rates** per file and per 1,000 rows,
  labelled as an estimate next to the free-tier actuals.
- **Demo story rebuilt on deploy**: adds client 7 (Bluewater Benefits) with a clean file accepted by the
  system and an exception waiting; **Sample files** card on Intake; `scripts/smoke_story.py` (read-only
  in the deploy workflow, `--full` in the **Smoke story** workflow).
- **Daily digest workflow** (`recurring-digest.yml`, disabled until `DIGEST_ENABLED`; Slack via
  `SLACK_WEBHOOK_URL`), **coverage badge** (CI writes `badges/coverage.json` on main).
- **Docs:** [implementation kit](implementation-kit/README.md) (nine documents), [case study](case-study.md),
  [demo script](demo-script.md), a README with architecture diagram, tour and results table.

### Added — Recurring feeds (Spec 1 Phase 8; ADR 0020)
- **After go-live, a client's next file is mostly handled by the platform.** A file for a client
  with an approved mapping version is *recurring*: unchanged columns **carry** their approved
  mapping with no model call (stored with provenance `carried from mapping vN`, approved by the
  non-login `system:recurring` user, one audit row per file). Only renamed and new columns go to
  Phase 5 and an analyst (the model is sent just those columns); a changed format is carried
  but forces an exception that prompts the reviewer to confirm the client's parse settings. If
  more than 30% of the columns changed it is a re-onboarding with full review.
- **Drift checks, counts only**: row count, per-field blank share and distinct counts, and the
  share of failing rules, against the client's last 3 accepted files (at least 2: below that a
  file is never auto-accepted). Limits are in `recurring/recurring.yaml`.
- **New final status `accepted`** (only `rules_run -> accepted`, only through the recurring
  accept path). A clean file is accepted by the system, **default-off per tenant**
  (`RECURRING_AUTO_ACCEPT_TENANTS`, set to `demo` in the compose and Render demos); anything else
  is an exception with reasons, accepted by a **manager** (four-eyes: not someone who approved a
  mapping on that file; a note is required, and a confirmation of the parse settings after a
  format change).
- **Exceptions screen** (`/ui/exceptions`) with a "Recently auto-accepted" list; `GET
  /recurring/exceptions`, `/recurring/auto-accepted`, `/files/{id}/recurring`, `POST
  /files/{id}/accept`. **Slack**: a `file.exception` event (reason counts and a link only) and a
  daily `recurring.digest` event (`python -m claims_onboarding.recurring digest`). HubSpot: the
  deal stays Live; only counts update. Migration 0009 adds `client_mapping_versions`,
  `recurring_checks` and `file_profiles`; `recurring backfill` gives clients that went live earlier
  a v1.
- **Data and results**: eight frozen recurring files for three clients with answer keys
  (`data/recurring`), and `docs/recurring-results.md`: all 24 planted changes detected, no
  planted file auto-accepted, 3 of 3 clean files and the near-limit file (rows x1.8) auto-accepted
  with 0% of columns needing re-review. Small and synthetic, with the limits stated.
- The assistant's recurring-exceptions intent is a follow-up (it would change the routing prompt
  and so the ADR 0019 evaluation).

### Added — "What's blocking client X?" assistant (Spec 1 Phase 7c; ADR 0019)
- **Ask in plain words on the Clients screen** (and `POST /assistant/ask`): "What's blocking
  CVH?", "Which clients are ready for sign-off?", "Who has letters awaiting approval?",
  "Which clients have watch-folder errors?". Read-only, any signed-in role. `GET
  /clients/{id}/blockers` returns the same facts with no model.
- **Facts first.** The model classifies the question into one of five fixed intents
  (constrained tool selection); code runs the matching tenant-scoped, read-only query and
  builds a numbered fact sheet; the model only words an answer from it. Writes ("approve the
  letter"), other-organisation and off-topic questions are refused with a pointer to the right
  screen, without revealing whether other clients or tenants exist.
- **Checked before shown.** Every line must cite real facts; every number must appear in the
  cited facts (numbers inside quoted staff text, such as an injected "999 blockers", don't
  count); links and markup are dropped. Missing blockers are added back from the facts; if the
  model fails the answer is built from the facts alone and says so. Audit rows hold counts, not
  the question.
- **Evaluation** (`docs/assistant-results.md`): a 25-question tuned set (prompt revised once
  after the first live run) and a separate 10-question held-out set frozen before any model ran
  on it; Gemini and Groq; quality and availability reported separately. Nothing invented or
  unsupported was shown on either set; held-out intent accuracy 88.9% (Groq) and 90.0% (Gemini),
  one false refusal (Gemini). Provider rate limits and JSON errors are an availability number.
- Fixed while building it: the watch-folder facts were ordered by a random id, so the same
  question could produce differently ordered prompts.

### Changed — tests never see live credentials
- Found in the 7b live check: a shell holding a real `HUBSPOT_TOKEN` made `test_demo_story` sync to a
  real HubSpot account. A repo-root `conftest.py` now removes every live credential from the
  environment for the whole session and for each test (provider keys, AWS, Azure, LangSmith,
  `HUBSPOT_*`, `GITHUB_DISPATCH_*`, `SLACK_WEBHOOK_URL`, Sentry). Tests marked `@pytest.mark.live` keep
  them and run only with `RUN_LIVE=1`; otherwise they are skipped with the reason shown (they used to
  be silently deselected). A test proves a real-looking token set before the run is gone inside it.

### Fixed — HubSpot sync could miss a change made while a sync was being sent
- Found in the live check of 7b. A status change that arrived after a client's sync had read its
  state was coalesced into that sync and never delivered, leaving the deal one step behind until
  `crm reconcile`. The outbox now claims a row (counts the attempt and commits) before sending, and
  coalescing only joins rows that haven't been claimed. Regression test added.

### Added — HubSpot sync (Spec 1 Phase 7b; ADR 0018)
- **Sales sees onboarding progress in HubSpot.** Each client is a company; each client's
  onboarding is one deal in an "Implementation" pipeline whose stage follows its latest file
  (Received, Mapping, Issues sent, Ready for sign-off, Live). One way, platform to HubSpot.
  The mapping (stages, status table, property names) is `crm/hubspot.yaml`.
- **Fields:** client name and code, stage, row count, open blockers, last event time and a
  link back. No row data, no PII, no rule details.
- **Once a deal is Live it never moves back**: later files only update the counts, time and
  link (enforced from our database and from HubSpot's current stage). Before go-live a corrected
  file moves it back to Received.
- **On the 7a outbox:** a `hubspot` destination (migration 0008) with its retries, backoff and
  resend on startup. Rows say "sync this client"; delivery reads the current state, so stale or
  out-of-order deliveries converge. Upserts by unique properties, so repeats never duplicate.
  A 429 waits for `Retry-After`.
- **Default-deny:** nothing syncs unless `HUBSPOT_TOKEN` **and** `HUBSPOT_TENANT` are set, and
  only that tenant syncs. The token is only ever the `Authorization` header: never stored or logged.
- **Commands:** `python -m claims_onboarding.crm setup [--prune-default-stages]` (properties
  and pipeline; on HubSpot Free it renames the default pipeline) and
  `python -m claims_onboarding.crm reconcile [--client CODE]` (re-sync everything; fixes drift).

### Added — issue letters, resubmission comparison and notifications (Spec 1 Phase 7a; ADR 0017)
- **Issue letters.** A file at `rules_run` with failing blockers gets a letter: a plain-English
  opening, then per issue the rule, severity, the client's own column heading, rows affected,
  up to three example row numbers and how to fix it. No claim value appears, masked or not.
  Versioned template; analysts edit the wording (every edit is a revision); a **manager who
  wrote no revision approves**; only then does the file move to `issues_sent`. HTML and PDF
  are frozen at approval and stored with the file.
  - Everything dynamic is escaped (tested with a `<script>` heading).
  - Before approval the PII detector reads the final text, edits included, and blocks it.
  - A rejected sign-off that sends the file back to the client drafts a letter prefilled
    with the reason; the file moves when it is approved.
  - `rules_run -> issues_sent` is no longer a plain status change.
- **Resubmission comparison.** When rules run on a corrected file, it is compared with the one
  it replaces: fixed, still open, new, regressed (by rule and the client's heading), plus row
  and column changes. Shown on the Rules screen and stored with the file.
- **Notifications.** `file.received`, `file.issues_sent`, `file.ready_for_signoff`,
  `file.live`: counts and links only. Slack incoming webhook (URL from the environment);
  signed (HMAC-SHA256, 5-minute window, constant-time compare) webhooks for other
  subscribers, with a reference receiver; an outbox with retries and backoff, resent on
  startup and by `python -m claims_onboarding.notify retry`; failures never block the
  workflow; no redirects; subscriber URLs get the watch-folder address guard; secrets are
  never logged.
- **Automation.** `claims-followup.yml` (started with `workflow_dispatch`, token with only
  Actions: write) creates a follow-up issue due in 3 business days containing only the
  client code, file id, counts and link. ADR 0017 notes Power Automate as the enterprise
  equivalent.
- Migration 0007; dependencies `reportlab` (runtime), `pypdf` and `types-reportlab` (dev).

### Tests — coverage follow-up to watch folders
- Mapping evaluation: the metric functions and the results document are tested on a
  3-column fixture with known answers (one wrong-confident, one abstained).
- Gateway provider registry: lookup, lazy creation, unknown provider, and the failover
  order along an alias's chain.
- Watch-folder failure paths (unreadable private key, host-key mismatch, refused password,
  S3 error on move, listing errors): each fails with a short code, leaves the file
  unmoved or tracked, and no password, key material or secret appears in an exception,
  log line, source row or audit entry. Name and path rules are covered directly.
- `ensure_drop_bucket` (moto).

### Added — watch folders: SFTP and S3-compatible sources (Spec 1 Phase 3b; ADR 0016)
- **Files arrive on their own** from a client's SFTP folder or S3-compatible bucket and go
  through exactly the upload pipeline (safety checks, duplicate detection, parsing,
  encryption, masking, intake report). Every intake and audit entry records its source
  (`upload`, `sftp`, `s3`); the Intake screen shows it as a badge.
- **Sources** (`file_sources`, migration 0006): per client, admin-only to create or edit,
  all changes audited. Credentials are sealed with the file keys, write-only in the API
  (`has_credentials` only), never logged, and must be entered again when the host, user,
  endpoint or bucket changes.
- **Security:**
  - SSRF guard: hosts and endpoints are resolved at create/update and before every
    connect, and refused if loopback, private, link-local (incl. 169.254.169.254) or an
    IPv6 equivalent, unless listed in `ALLOWED_SOURCE_HOSTS`; the checked address is the
    one connected to.
  - SFTP host keys are pinned per source and verified before any password is sent.
  - Only the configured folder or prefix is listed (no recursion; directories and
    symlinks ignored); names get the upload rules; moves can't leave the source folder.
- **Polling:** `python -m claims_onboarding.ingestion poll [--source ID]` and a **Poll
  now** button. Idempotent ledger (`source_objects`) by path, size, mtime/ETag and
  SHA-256; accepted files move to `processed/`, rejected ones to `rejected/` with a
  `.reason.txt`; if moving isn't allowed the file is only tracked; files still being
  written are skipped; timeouts, retries with backoff and a per-run limit (20).
- **Local demo:** an SFTP server and an S3-compatible bucket (images pinned by digest)
  in the compose demo profile; client 1 (NWH) starts with an SFTP source and a waiting
  file, pulled by **Poll now**. The hosted demo has no poller.
- **Dependencies:** `paramiko` (LGPL-2.1, imported as a library); dev: `moto`,
  `types-paramiko`.
- **Tests:** idempotency (restart, put-back, same bytes under another name), changed
  host key, partial file, rejected file with reason, tracked-only, retries and timeouts,
  `../` names and symlinks, every SSRF case, credentials never in responses, logs, audit
  or database columns, tenant isolation, roles, and three synthetic files through each
  source.

### Changed — live demo URL
- The bare URL `/` now redirects to `/ui` (HTTP 307), so the hosted demo's root link opens
  the home screen instead of `{"detail":"Not Found"}`.
- README "Live demo" links https://claims-onboarding-demo.onrender.com/ui.

### Fixed — Render start command
- On Render, the container exited 127 at start: the quoted `sh -c '...'` `dockerCommand`
  reached `sh` with its quotes still on, so `sh` looked for a program named after the
  whole line. `render.yaml` now has no `dockerCommand`. The image's exec-form `CMD` runs
  `scripts/start_runtime.sh`, which starts the claims app on `$PORT` when
  `START_APP=claims` (the default is still the platform app). A test keeps it that way.

### Changed — Render region
- `render.yaml`: the service is created in **Virginia** (with Neon in AWS `us-east-1`)
  instead of Frankfurt. Render can't change the region after creation.

### Added — hosting on Render free, light profile (ADR 0008)
- **The light deployment profile.** Same code; environment variables choose it.
  - Gemini embeddings through the gateway (`MAPPING_EMBEDDER=gemini`, 384 dims) instead
    of local e5-small.
  - Every chat input the rules don't block goes to the LLM injection classifier
    (`GUARD_LLM_CLASSIFIER_SCOPE=all`, `demo-free`) instead of the local ML classifier.
  - spaCy `en_core_web_sm` instead of `lg`.
  - Free-text claim columns masked entirely (`CLAIMS_FREE_TEXT=mask`).
  - `RUNTIME_PROFILE=light` builds an image without local models: 267 MB vs 986 MB.
- **Measured:**
  - under a hard 512 MB limit, light peaks at 349 MB; the full profile is out of memory;
  - mapping on held-out clients: 100% accuracy and 0 wrong-confident in both profiles;
  - injection and PERSON recall are lower in light.

  Everything is in `docs/deploy-profiles.md`, shown on the site at `/ui/profiles` and
  linked from the home footnote. The home screen shows the light run's own mapping
  results.
- **Caps on every AI call:** a gateway `before_call` hook (`CallRefused`) and
  `ai_platform_demo.metering` count every completion against the demo's daily call and
  token caps, including the injection classifier's calls.
  - Claims app: `DEMO_AI_CAPS=true`. A cap answers 429 "Demo limit reached".
  - Platform demo: classifier calls are now counted too.
- **Render:**
  - `render.yaml`: free plan, Docker, `/healthz`, builds from the `deploy` branch.
  - Neon stays the database.
  - The deploy workflow seeds the walkthrough story and smoke-checks the claims app. It
    waits until `/summary` reports the new commit (`RENDER_GIT_COMMIT`) and the `light`
    profile.
  - The nightly reset rebuilds the story.
  - Setup steps: `docs/deploy-render.md`.
- **Guest logins** on the claims sign-in card (`/ui/guests`): guests only, never the admin.
- `scripts/injection_profiles.py` scores injection the way the live guard runs, LLM
  classifier included.
- ADR 0013 notes that the mapping calibration was fitted on e5 and not refit for Gemini
  embeddings; the light run still had 0 wrong-confident.

### Fixed
- **LLM injection classifier:** it had a 100-token budget. Groq `gpt-oss-20b` (behind
  `fast`) spent it reasoning and returned no JSON, so the guard failed closed and blocked.
  It now has 600 tokens and a configurable alias (`GUARD_LLM_CLASSIFIER_MODEL`).
- **Mapping with a remote embedder:** an embedding outage or rate limit returned HTTP 500.
  Retrieval now steps aside, like a failed model call, and the run says "retrieval
  unavailable".
- **Mapping retrieval:** it now compares only vectors from the same embedder.

### Added — local demo walkthrough (claims onboarding)
- **One command:** `scripts/demo_up.sh` / `scripts/demo_up.ps1` generate any missing
  secret into `.env` (never printed), start the compose demo profile, wait, and open
  `http://127.0.0.1:8081/ui`. `scripts/demo_reset.sh` / `.ps1` wipe and restart.
- **Compose:** new `claims` service (same image, restricted app role, read-only, localhost
  only) and a `claimsstore` volume; the `migrate` job now also seeds the story
  (`scripts/seed_walkthrough.py`). The image carries the synthetic data and the committed
  results; `CLAIMS_DATA_DIR` / `CLAIMS_DOCS_DIR` locate them in an installed package.
- **Story seed** (`claims_onboarding.demo_story`): client 12 masked; client 2 mapped with
  rules run, at `issues_sent`; client 5 (a corrected file) at `ready_for_signoff` with
  mappings approved by demo-analyst; one suspicious AI rule draft. Idempotent; `--reset`.
- **Screens:** `/ui` home (the six steps plus headline results), new Clients, Privacy
  report and Sign-off screens; one shared header (who's signed in, switch user), layout,
  status badges and file pickers on every screen; no raw JSON or pasted file IDs.
- **API (read-only):** `GET /files`, `GET /summary` (files processed plus numbers from the
  committed results), `GET /rules?file_id=` (what each draft would flag, and whether it's
  suspicious), `mapping_approvers` on file detail, `suspicious` on rule previews.
- The mapping results doc now records the privacy numbers it was run with
  (`privacy_numbers`).
- `docs/demo-walkthrough.md`: the click path and which login to use at each step, with
  screenshots in `docs/demo-screenshots/`.

### Changed — Phase 6 follow-ups
- **AI rule suggestions:**
  - exact duplicates of existing rules are hidden (counted); same-check,
    different-severity proposals show as variants;
  - a suggestion that would flag more than 20% of rows is marked **"suspicious: review
    carefully"** in the API, `/ui/rules` and the results doc;
  - the results doc lists tokens per file (Groq about 4.4k and Gemini Flash-Lite about
    2.4k per rules call).
- **Demo:**
  - the `demo-free` alias is now **Gemini 3.5 Flash-Lite first, Groq `gpt-oss-120b`
    fallback**;
  - new **daily token budget per provider** (Gemini 500k, Groq 180k, env-overridable),
    checked before each call, so visitors see "Demo limit reached" instead of a
    provider's HTTP 429;
  - a provider out of budget or failing falls back to the next.
- `docs/plan.md`: Phase 6 Done.

### Added — Claims Onboarding, Spec 1 Phase 6: rules (ADR 0015)
- **Rules engine** (`claims_onboarding.rules`):
  - structured rules with the old engine's plain-language phrases in both directions;
  - the old engine's exact semantics;
  - date-relative rules use the file's **received date**, never the wall clock.
  - The built-in library (32 rules from the dictionary) agrees with the error keys on all
    26 files (681 errors). Client 1 week 1: the original 52 plus 4 derived `paid_date`
    errors.
- **Running rules:**
  - uses decrypted values in memory and the approved mappings;
  - examples are masked values only;
  - a required field with no mapped column is one blocker; unmapped optional fields are
    skipped and listed;
  - recommends `issues_sent` or `ready_for_signoff`.
- **No-code rule builder:**
  - validated form with a live preview (counts and masked examples);
  - drafts are versioned and need **someone else's** approval; rejection needs a reason;
  - everything is audited.
- **AI-suggested rules:**
  - one gateway call per file on masked field profiles;
  - proposals are validated and deduplicated, with flagged counts computed locally;
  - accepting one creates an `ai` draft, which still needs approval.
- **Evaluation** (`python -m claims_onboarding.rules.evaluate`): agreement, performance
  and AI suggestions scored as hits, false positives and unverified, per client and per
  model. Results are in `products/claims-onboarding/docs/rules-results.md`.
- **Migration 0005:**
  - clients: `date_format` and `amount_style`;
  - `rule_definitions`: `rule_type`, `params`, `decided_by`/`decided_at`,
    `rejected_reason`, `model`; kind `ai`; status `rejected`;
  - `rule_results`: `note` and `as_of`.
- **API:** run, results, rules list and draft, preview, decision, suggestions, client
  formats.
- **Screen:** `/ui/rules`.
- **Performance:** 100k rows in about 1 s (budget 10 s), about 50 MB peak memory.

### Changed — Claims privacy: default-deny masking (ADR 0013)
- A column the classifier doesn't recognise as PII is now **masked by default**
  (`UNCLASSIFIED`, format-preserving surrogates). It stays unmasked only if its values are
  positively safe:
  - amounts;
  - ICD-10, procedure or revenue codes;
  - small integers;
  - a small closed set of words, with at least 50 rows, no digits and mostly one-word
    values.
- The privacy report says "masked by default (unclassified)". Analyst corrections can
  still unmask a column.
- Dates read as plain dates also get the 90+ rule.
- **PII columns left unmasked:** clients 1–13 now 0 of 208. Before, held-out was 16 of 50
  (recall 0.68). Non-PII columns now masked unnecessarily: 5 of 207 (adjustment-reason
  codes such as `CO-45`).

### Added — Claims Onboarding, Spec 1 Phase 5: AI column mapping (ADRs 0013, 0014)
- **Held-out clients 11–13**, frozen before any mapping code (hash-pinned): mainframe
  all-caps, French, terse abbreviations in `.xlsx`. Never used for fitting or tuning.
- **Pipeline:**
  - the old app's heuristics, ported with their 0.5/0.15 thresholds;
  - e5-small retrieval over the dictionary and the tenant's approved mappings (pgvector);
  - one gateway call per file with a structured-output schema; headers and samples inside
    `wrap_untrusted`;
  - combined into a calibrated confidence with one-to-one assignment; abstains or flags
    ambiguity instead of guessing.
- **Header screen:** a header that reads like an instruction is withheld from the model
  and left to the analyst.
- **Migration 0004:** pgvector, `mapping_runs`, `mapping_examples`, and `reason`/`sources`/
  `run_id` on `mappings`.
- **Decisions:** approve, reject or edit, including bulk approve. Approvals teach retrieval.
- **API and screen:** `POST`/`GET /files/{id}/suggestions`,
  `POST /files/{id}/mapping-decisions`, and `/ui/mapping`.
- **Evaluation** (`python -m claims_onboarding.mapping.evaluate`):
  - configurations, learning test, injection test and masking effect;
  - committed results in `products/claims-onboarding/docs/mapping-results.md`;
  - cached Groq and Gemini answers (masked synthetic data only).
  - Gemini runs on 3.5 Flash-Lite; full Flash returned HTTP 503 (overloaded) on the free
    tier.
  - Result: no wrong-confident suggestions in any configuration, held out included.
- **Embedder:** pinned `multilingual-e5-small` (MIT, int8 ONNX), fetched by the model
  downloader and cached in CI.

### Changed
- **Gateway:** Groq retired its Llama models. The catalogue now uses `gpt-oss-120b` and
  `gpt-oss-20b` (alias `groq-oss`), which fixes the `demo-free` and `fast` aliases.
- **Gateway Gemini adapter:** now uses Gemini's OpenAI-compatible endpoint (key sent as
  `Authorization: Bearer`) instead of `google-genai`, which is dropped. New aliases:
  `gemini-35-flash` and `gemini-35-flash-lite`.
- **Gateway embeddings helper:** keeps response order when a provider omits `index`
  (Gemini).
- **ADR 0014:** the embedding comparison now has a Gemini row: top-1 0.876 vs e5-small's
  0.694. Kept local for now; switching is a candidate follow-up.

### Added — Claims Onboarding, Spec 1 Phase 4: privacy (ADR 0012)
- **Column classification** (`privacy/classify.py`):
  - 15 types;
  - per-client corrections first, then header hints (some checked against the values),
    then values alone;
  - each column gets a confidence and a method.
- **Masking at intake** into `file_rows.masked`:
  - format-preserving, per-file HMAC surrogates for identifiers (same length and
    character classes, valid NPI/Luhn check digits, never an original value or a type
    label);
  - year-only dates that keep their shape (`##/##/2024`); `90+` for DOBs aged 90 or over;
  - ZIP3 (`000` for restricted areas);
  - Presidio only on free-text columns.
  - NPIs and claim IDs are masked (a conservative choice).
- **Privacy report** per file (`claims.privacy_reports`): types, confidence, method,
  masked counts, unmasked columns with reasons, timing. No values.
- **API:**
  - `GET /files/{id}/privacy-report`;
  - `PATCH /files/{id}/pii-classifications`: re-masks the file and saves the corrections
    on the client (`clients.pii_overrides`) for its next files.
  - Both are analyst and above, and audited.
- **Status guard:** `received → masked` only with a privacy report. The Phase 1
  strict-xfail test is now a passing test.
- **`build_model_context(file, n=5)`:** headers plus masked sample rows; the only path from
  claims data to a model.
- **DB-enforced delete guard (migration 0003):** a `BEFORE DELETE` trigger on `file_rows`
  and `file_columns`. A delete needs `SET LOCAL claims.tenant_id` set to the row's tenant
  and the parent file at `received`; only the owner is exempt. `file_rows` gets a
  column-level `UPDATE (masked)` grant.
- **Synthetic PII truth key** per file (`weekN.pii.json`, in the manifest and verified by
  the checker).
- **`python -m claims_onboarding.privacy.evaluate`:** classification precision and recall,
  and masking ms per 1,000 rows. In-sample results: 158 PII columns, precision and recall
  1.0, about 55–65 ms per 1,000 rows. With headers hidden, recall is 0.57.
- **Tests:**
  - DB delete guard via direct SQL as the app role;
  - column-only UPDATE grant;
  - consistent and per-file surrogates; no type names in masked values;
  - safe-harbor dates and ZIP codes;
  - the privacy report has no values;
  - corrections persist;
  - status guard; tenant isolation; roles;
  - no PII in model prompts for all 20 synthetic files (fake gateway).

### Changed
- `docs/plan.md`: 3a Done. Build order is now 4 (privacy), 5 (AI mapping), 6 (rules),
  then 3b, 7, 8, 9.
- `claims-onboarding` depends on `ai-platform-gateway` (used by the prompt test now, by
  mapping in Phase 5).

### Added — Claims Onboarding, Spec 1 Phase 3a: upload ingestion (ADR 0011)
- **`claims_onboarding.ingestion`:** one pipeline behind a `FileSource` interface
  (upload now; SFTP and S3 watch folders in 3b).
- **Safety checks before parsing:**
  - size limit; filename cleaning (no paths or control characters);
  - extension allowlist and content sniffing (executables, PDFs, archives,
    workbook-as-CSV refused);
  - xlsx zip-bomb guard;
  - exact duplicates (same SHA-256 per client) rejected and audited.
- **Detection:**
  - encoding: BOM → UTF-8 → cp1252 → latin-1 fallback;
  - delimiter, header offset, TOTAL/TRAILER footer (reconciled with column sums), xlsx
    sheet;
  - per-client overrides saved on the client and reused.
  - All 20 synthetic files parse exactly.
- **Envelope encryption:** a per-file Fernet data key, wrapped by `CLAIMS_FILE_KEYS`
  (rotatable), encrypts the raw file in object storage and every parsed row in
  `claims.file_rows`.
- **Keyed hashes:** row and file-rows hashes are per-tenant HMAC-SHA256 from
  `CLAIMS_HASH_KEYS` (rotatable), never plain SHA-256. Near-duplicate files are flagged.
- **Migration 0002:** `claims.intakes` (every attempt; rejected ones never become files),
  `claims.file_rows`, storage and hash columns on `files`, `clients.parse_overrides`.
- **Intake report:** positions and column names only, never values. Formula-like cells
  are flagged (plain numbers exempt); `neutralise_for_export()` is ready for exports.
- **API:**
  - multipart `POST /clients/{id}/files` (replaces the JSON registration);
  - `GET /intakes/{id}`, `GET /files/{id}/intake`, `PATCH /files/{id}/parse-overrides`;
  - analyst+, audited; the `/ui/intake` screen.
- **Storage and retention:**
  - `LocalStore` / `S3Store`;
  - retention purge (default 30 days, audited) in the nightly workflow, behind
    `CLAIMS_STORAGE`;
  - docker-compose `claims` profile with a digest-pinned legacy MinIO build (MinIO no
    longer publishes community images).
- **Dependencies:** `boto3`, `cryptography` and `python-multipart` are now explicit pins
  in claims-onboarding (all were already locked).

### Added — Claims Onboarding, Spec 1 Phase 2: synthetic claims data (ADR 0010)
- **Target dictionary** `products/claims-onboarding/data/dictionary/claims_v1.json`: the
  12 original fields plus optional `paid_date` (`not before service_date`), with types,
  formats, rules and severity.
- **20 synthetic extracts** (week 1 and week 2) for 10 fictional health plans under
  `products/claims-onboarding/data/synthetic/`:
  - formats: CSV, pipe, tab, `.xlsx`, latin-1, UTF-8 BOM, title lines + TOTAL footer;
  - per-client date formats, `$` amounts and ID patterns;
  - vendor, abbreviated, mixed-case and accented headers, an ambiguous date pair, a
    renamed-but-same field and extra unmapped columns;
  - 5–60 planted errors per file;
  - week 2: one renamed header, one new column, a different error mix.
- **Answer keys per file** (mapping key, error key with row and physical line) and a
  SHA-256 manifest. The two-way checker requires every keyed error to be found and
  nothing else.
- **Client 1** is the original 2,000-row sample: only its procedure codes are replaced
  by synthetic `Z` codes. Its 52 errors match the original key exactly; 4 derived
  `paid_date` errors are marked separately.
- **Procedure codes** are `Z` + 4 digits everywhere, with no descriptions. NPIs are
  synthetic and Luhn-valid. Names and addresses come from seeded Faker.
- **`python -m claims_onboarding.synthetic generate | check | seed`.** The seed loads
  the dictionary, clients and week-1 file metadata into the demo tenant as the non-login
  `system:seed` account.
- **Ops:**
  - the nightly demo reset clears the demo tenant's claims data and re-runs the seed;
  - deploys migrate the claims schema and grant the app role exact claims privileges
    (new `extra_grants` / `keep_usernames` parameters on the core demo ops).
- **Dependencies:** `openpyxl==3.1.5` (claims) and `types-openpyxl` (dev).

### Added — Claims Onboarding, Spec 1 Phase 1: multi-tenant data model (ADR 0009)
- `products/claims-onboarding` (package `claims_onboarding`), a new uv workspace member.
- **Schema `claims`** (own Alembic env, migration 0001): clients, data_dictionaries
  (versioned), files (status lifecycle), file_columns, mappings (suggested / approved /
  rejected, confidence, model, approver), rule_definitions (versioned, built-in vs
  analyst), rule_results, issue_letters, go_live_signoffs.
- **Tenant isolation** in the service (TenantScope; other tenants' IDs are 404) and in
  the database (composite `(tenant_id, …, id)` foreign keys; a mapping's column must
  belong to its file, and a resubmission must follow a file of the same client).
- **File status machine** with send-back (reason required) and guards:
  - no undecided mappings before `rules_run`;
  - zero failed blocker rules before `ready_for_signoff`, otherwise only `issues_sent`;
  - every move out of `ready_for_signoff` is a sign-off: approved → `live`; rejected
    (reason required) → `under_review` (internal fix) or `issues_sent` (client
    resubmits), with both the decision and the status change audited.
- **Roles:** viewer read-only, analyst maps and reviews, manager (admin) signs off.
  Four-eyes: whoever approved a file's mappings can't sign it off.
- **Audit:** a `claims.*` audit row for every change, in the same transaction.
- **FastAPI app** mounting auth, observability and guardrails, with minimal endpoints.
- **Docs:** `products/claims-onboarding/docs/current-state.md` (the old app: reuse vs
  replace), ADR 0009, the Spec 1 phase list in `docs/plan.md` and the product README.
- **Issues:** rrvelmineti/ai-portfolio#15 (audit hash chaining, platform-backlog);
  rrvelmineti/claims-onboarding-platform#14 (wrong "Deploy to Render" link).

### Added — Free deployment, host pending (ADR 0008)
- **Image:** multi-stage `Dockerfile` (`python:3.12-slim` Debian 13 and uv, both pinned
  by digest; Debian security updates applied, no pip at runtime; non-root uid 10001,
  healthcheck, models baked in, no secrets), built with the same `scripts/build_runtime.sh` a host's build
  command runs; runtime `serve` group for uvicorn; `scripts/start_runtime.sh`.
- **docker-compose `demo` profile:** Postgres, a one-shot migrate job (owner role) and the
  app as the restricted `ai_portfolio_app` role on a read-only filesystem.
- **Database roles** (`ai_platform_demo.roles`): idempotent bootstrap with exact grants;
  the app role can only SELECT and INSERT on the audit log; refuses tables without a
  privilege decision. `scripts/migrate_and_bootstrap.py`.
- **Audit retention:** auth migration 0002 lets only the owner delete audit rows older
  than 7 days inside a retention transaction; UPDATE and TRUNCATE stay blocked for all.
- **Demo:** landing page with guest logins only (never the admin); `POST /demo/ask` with
  per-user/per-IP rate limit, per-guest/global daily and monthly caps ("Demo limit
  reached", 429 + `Retry-After`) and the free-only `demo-free` alias (Gemini, then Groq).
- **Nightly reset** (`ai_platform_demo.reset`, `scripts/reset_demo.py`): clears visitor
  data, restores guests, keeps today's and the month's counters, prunes old demo audit
  rows and writes a `demo.reset` entry.
- **Trusted proxies:** `TRUSTED_PROXY_CIDRS`; `X-Forwarded-For` is used only from those
  ranges (right-most untrusted hop), so spoofed headers can't dodge rate limits.
- **CI:** image build + Trivy (CRITICAL with a fix fails), container smoke test, compose
  validation, Terraform fmt/validate/tflint/checkov. `deploy.yml` and `demo-reset.yml`
  exist but are off until `DEPLOY_ENABLED` / `DEMO_RESET_ENABLED` are set.
- **Dependabot:** weekly grouped updates for Docker base images, GitHub Actions and uv.
- **`infra/terraform`:** AWS modules (network, ecr, database, secrets, service) and a
  production composition. Never applied.
- **Docs:** ADR 0008, `docs/architecture.md`, README "Live demo".

### Changed
- `scripts/seed_demo.py` logic moved to `ai_platform_demo.seed`; `--reset-passwords` now
  also restores the role and active flag.
- The demo app no longer runs migrations at startup unless `RUN_MIGRATIONS_ON_START=true`,
  and loads the guardrail models on the first AI call.

### Added — Guardrails v2 (ADR 0007)
- **Local ML injection classifier** behind a `PromptClassifier` interface:
  - Horizon-Labs `prompt-injection-guard-small` (int8 ONNX, Apache-2.0 with the mmBERT
    MIT notice), pinned revision `0c8139d1` with Hub SHA-256 checks;
  - only the ONNX model, `tokenizer.json` and `config.json` are loaded;
  - `scripts/download_guard_model.py`; CI caches it; fail closed when enabled but missing.
  - New pinned dependencies: `onnxruntime==1.32.0`, `tokenizers==0.23.3` (no torch or
    transformers).
- **One decision rule** (`injection/decision.py`) for the guard and the evaluation:
  - rules 0.70 block / 0.40 flag (unchanged);
  - classifier 0.80 block / 0.70 flag;
  - chat may be blocked; `wrap_untrusted` content is only flagged; content past 64 windows
    is flagged as unscanned.
  - Thresholds chosen on tuning data only: `scripts/tune_injection_thresholds.py`,
    `docs/injection-thresholds.md`.
- **PII:**
  - obfuscated emails;
  - PO Box, rural-route, military and unit addresses, with an address merge step so no
    partial address is left;
  - written-out dates of birth (en/fr/de/es) near DOB words;
  - member, policy and claim IDs with separators or in either case;
  - README worked example for tenant formats.
- **Evaluation:**
  - partial-leak metric per entity;
  - held-out v1 marked seen, held-out v2 frozen and scored once;
  - deepset train split for tuning (`download_public_eval.py --split train`);
  - `guardrails_report.py --heldout-v2`;
  - the classifier comparison (`eval/CLASSIFIER_COMPARISON.md`) and before/after notes in
    `docs/guardrails-results.md`.
- **Results on unseen data:**
  - v2 injection 5/40 → 29/40, with benign 2/40 → 3/40;
  - deepset test 6/60 → 24/60;
  - v2 PII 38/65 → 50/65 (42/56 without 8 lines that were used as probe inputs during
    development, disclosed in the results).

### Added — Held-out guardrails evaluation (ADR 0006)
- `eval/heldout/`: frozen held-out set (60 PII lines with 83 values, 40 attacks, 40 benign
  look-alikes), committed before any scoring, pinned by `MANIFEST.sha256` (checked by a
  test). No human-written samples; see its README for the independence caveat.
- `scripts/convert_tagged_samples.py` (`ai_platform_guardrails.eval_tags`): inline-tagged
  samples (`[PERSON: …]`, `ATTACK:`, `BENIGN:`) to JSONL with exact, validated spans.
- `scripts/download_public_eval.py`: `deepset/prompt-injections` test split, pinned by
  revision and content SHA-256, written to the gitignored `eval/public/`.
- `scripts/guardrails_report.py --heldout --public`: development, held-out and public
  numbers side by side in `docs/guardrails-results.md`; misses listed by id only.
  Report only: CI prints the held-out comparison but gates on the development set.
- NPI-vs-phone overlap tests, including one known mislabel as `xfail(strict=True)`.
- First results: injection detection 100% on development, 42.5% held-out, 10% public;
  benign false positives 0%, 5% and 0%. No detector changes.

### Added — Phase 0.5: Guardrails
- `ai_platform_guardrails` (`core/guardrails`):
  - **Fail closed:** if a guardrail errors, the AI call is blocked.
  - **PII masking** with Presidio and `en_core_web_lg`:
    - custom recognizers: MEMBER_ID, CLAIM_NUMBER, POLICY_NUMBER, NPI (Luhn),
      DOB-in-context, street addresses, US phone formats, Luhn card numbers, bank
      accounts; per-tenant YAML patterns;
    - typed, consistent placeholders; `unmask()` from a request-scoped vault that is
      never logged;
    - `mask_records()` and `privacy_report()`; HIPAA Safe Harbor mode.
  - **Layered injection defence:**
    - normalisation and decoding, weighted rules (6 languages), an optional LLM
      classifier;
    - `wrap_untrusted()` fences, where content is flagged rather than blocked;
    - a canary token, blocking of exfiltration links, a tool allowlist;
    - `guardrail.blocked` / `guardrail.flagged` audit rows.
  - **Per-product topic policy** with refusals (example policies for Rewards Advisor and
    Meal Vision).
  - **Approval gate:** `guardrails.approval_requests`, four-eyes, expiry,
    role-based visibility, `/approvals` router, audited decisions.
  - `install_guardrails()` / `configure_guardrails()`.
- Gateway:
  - `ai_platform_gateway.guards` (Guard protocol, `PassthroughGuard` for unit tests);
  - `pii` = mask / block / off (off requires a logged `pii_reason`) and `injection` =
    block / flag / off;
  - result fields `mapping_id`, `pii_entities`, `injection_score`, `guard_flags`,
    `output_flags`;
  - `GuardrailError`, `GuardrailBlocked`, `PolicyViolation`.
- Observability: LangSmith content always goes through the PII masker first.
- Evaluation:
  - synthetic corpus in `eval/`: 190 texts, a 40-row claims table, 35 attacks and 35
    benign look-alikes;
  - `scripts/guardrails_report.py` and `docs/guardrails-results.md`;
  - a CI gate on the targets.
- Demo: `/demo/refunds` creates an approval request; the seed adds `demo-reviewer` as a
  second approver.
- Docs: ADR 0005, `docs/ai-use-policy.md`, `core/guardrails/README.md`.

### Fixed — Phase 0.5
- `presidio-analyzer` DEBUG logs contained analysed text; that logger is capped at
  WARNING.

### Added — Phase 0.4: Observability
- `ai_platform_common.context`: per-request `RequestContext` (request_id, tenant, user,
  route template, product) and a pure-ASGI middleware that reuses or creates
  `X-Request-ID` and echoes it in the response.
- Logging:
  - JSON lines with the request context on every line;
  - key-based `redact()` / `RedactionFilter` (password, token, secret,
    authorization, api_key, cookie, ...), with token counts kept;
  - uvicorn, FastAPI and SQLAlchemy logs routed through it.
- `ai_platform_observability` (`core/observability`):
  - `install_observability(app, session_factory, product=...)`;
  - one `http.access` line per request (route template, status, latency);
  - Prometheus `/metrics`, `/healthz`, `/readyz` (503 when the DB is down);
  - optional Sentry with no-PII data collection and redaction.
- AI-call tracing:
  - one `observability.llm_calls` row per call, with cost and latency and no text
    (Alembic migration);
  - LLM metrics;
  - optional LangSmith runs: metadata only, content behind `LANGSMITH_LOG_CONTENT`
    and the `redact_content()` hook;
  - `traced()` groups workflow steps;
  - tracing failures never break an AI call.
- Gateway: `complete()`/`embed()` take the request id, tenant, user and product from
  the context; prompt/response text reaches hooks only when capture is enabled.
- `scripts/usage_report.py` (cost, calls, avg/p95 latency and fallback rate per
  product, provider and day) and `scripts/smoke_observability.py` (live).
- ADR 0004 and `core/observability/README.md`.

### Changed — Phase 0.4
- Auth uses the shared request context: `RequestInfo` and auth's request-id middleware
  are removed; `audit()` takes request details from the context; `AuditMiddleware` is
  pure ASGI.
- `ai_platform_common.testing` holds the shared Postgres test-database helpers.
- `fake_gateway()` treats providers it wasn't given as unconfigured.

### Added — Phase 0.3: Authentication, roles and audit log
- `ai_platform_auth` (`core/auth`), mounted by any FastAPI product with `Auth.install(app)`:
  - Endpoints: `/auth/login` (OAuth2 form plus tenant), `/refresh`, `/logout`, `/me`;
    admin `/users` (create, list, role, deactivate, unlock); superadmin `/tenants`.
  - Dependencies: `get_current_user`, `require_role` (admin > analyst > viewer),
    `require_superadmin`, `get_tenant_scope`.
- Postgres schema `auth` with Alembic migrations:
  - `tenants`, `users` and `refresh_tokens`;
  - an append-only `audit_log`, with a trigger that blocks UPDATE, DELETE and TRUNCATE.
- Security:
  - Argon2id passwords (12+ characters);
  - HS256 access tokens valid 15 minutes, with a startup check that `JWT_SECRET`
    is at least 32 bytes;
  - rotating 7-day refresh tokens with reuse detection that revokes the whole family;
  - lockout after 5 failures for 15 minutes, with one generic login error;
  - per-IP login rate limiting behind a `RateLimiter` interface;
  - tenant isolation through `TenantScope`.
- `audit()` helper, request-ID middleware, and audit middleware for every write request.
- `ai_platform_common.db`: engine, sessions, Alembic migrations runner.
- `docker-compose.yml` (Postgres 16 with pgvector); a CI Postgres service container,
  with database tests required in CI.
- `scripts/seed_demo.py` (demo tenant and users, passwords from env vars) and
  `core/auth/demo_app.py` (one endpoint per role).
- ADR 0003 and `core/auth/README.md`.

### Changed — Phase 0.3 cleanup
- Renamed the top-level `platform/` folder to `core/` (package names unchanged) and
  removed the pytest stdlib-`platform` workaround; the regression test stays.
  See the ADR 0001 revision note.
- Gateway: the `gpt-4o-mini` alias is now `openai-mini` and routes to `gpt-6-luna`,
  OpenAI's named replacement for the deprecated `gpt-4o-mini`. The `fast` chain
  ends in `gpt-6-luna` as well.

### Added — Phase 0.2: Model gateway
- `ai_platform_gateway` (`platform/gateway`): `complete()` / `embed()`, the single
  entry point for AI model calls, with `CompletionResult` / `EmbeddingResult`.
- Provider adapters on official SDKs: Anthropic, OpenAI, Azure OpenAI, AWS Bedrock
  (boto3 Converse + Titan embeddings), Google Gemini (google-genai), Groq.
- `models.yaml`: model catalog and aliases (`default`, `best`, `fast`, `vision`,
  `default-embed`, `titan-embed`, `claude-sonnet`, `gpt-4o-mini`, `gemini-flash`,
  `groq-llama`) with ordered fallback chains, prices, context limits and
  capability flags (`supports_temperature`, `supports_images`, `supported_dimensions`).
- Reliability:
  - per-call timeouts;
  - tenacity retries (3 attempts, exponential backoff + jitter) on 429/5xx,
    timeouts and connection errors only;
  - failover across providers, skipping unconfigured or incapable entries;
  - gateway exception hierarchy, including `NoProvidersConfigured` and
    `AllProvidersFailed` (with its attempt list).
- Structured output via `response_schema` (pydantic validation, one repair retry).
- Cost tracking from confirmed prices only. Unverified prices give
  `cost_usd = null` and `cost_unknown=true`.
- One structured JSON log line per call (no prompt text unless `DEBUG_LOG_PROMPTS`),
  plus the `on_call_complete` hook list for Phase 0.4 tracing.
- `langchain_adapter.py`: `GatewayChatModel` and `GatewayEmbeddings`.
- `ai_platform_gateway.testing`: fake providers for product unit tests.
- `ai_platform_common.config` (env-var helpers) and `ai_platform_common.logging`
  (JSON formatter).
- `scripts/smoke_gateway.py` live smoke table, and the `live` pytest marker
  (deselected by default).
- Gateway env vars in `.env.example`; ADR 0002.

### Fixed — Phase 0.2
- pytest `--import-mode=importlib` replaced the stdlib `platform` module with the
  repo's `platform/` folder during test runs, which broke botocore and truststore.
  A root `conftest.py` now prevents this, and a regression test guards it.


### Added — Phase 0.1: Platform foundation
- `CLAUDE.md` with project goal, stack, coding and workflow rules.
- Monorepo folder structure (`platform/`, `products/`, `infra/terraform`,
  `.github/workflows`, `docs/decisions`) with a README in each folder.
- uv workspace on Python 3.12 with lockfile (`uv.lock`).
- Ruff (lint + format), strict mypy, pytest with an 80% coverage gate.
- Pre-commit hooks (Ruff, mypy, whitespace/YAML/TOML checks, private-key detection).
- GitHub Actions CI running lint, format check, type check and tests on every PR.
- Sample package `ai_platform_common` with tests.
- `docs/plan.md` and ADR 0001.
