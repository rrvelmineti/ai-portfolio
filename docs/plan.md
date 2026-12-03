# Plan

Build order: shared platform first, then products one at a time. Each phase is
planned, approved, built on its own branch, and recorded in `CHANGELOG.md`.

Status values: **Not started** · **In progress** · **Done**

## Platform

Shared foundation used by every product: gateway, auth, observability (JSON
logging, tracing, LangSmith), guardrails (Presidio PII redaction, LLM safety),
common utilities, CI and infrastructure.

- Status: **In progress**
- Phases:
  - 0.1 Foundation (repo structure, tooling, CI) — **Done**
  - 0.2 Model gateway (`ai_platform_gateway`: providers, routing, fallback,
    retries, cost, logging, LangChain adapter) — **Done**
  - 0.3 Auth (`ai_platform_auth`: tenants, users, roles, JWT + rotating refresh
    tokens, lockout, rate limiting, append-only audit log; `platform/` renamed to
    `core/`) — **Done**
  - 0.4 Observability (`ai_platform_observability`: request context, JSON logs with
    redaction, access log, `llm_calls` table, LangSmith, Prometheus metrics, health,
    Sentry, usage report) — **Done**
  - 0.5 Guardrails (`ai_platform_guardrails`: Presidio PII masking with Safe Harbor
    mode, layered prompt-injection defence, topic policy, human approval gate,
    evaluation corpus with CI targets) — **Done**
    - Follow-up: held-out and public guardrails evaluation, report only (ADR 0006)
      — **Done**
    - Follow-up: guardrails v2 (local ML injection classifier, per-layer thresholds,
      PII leak fixes, held-out v2; ADR 0007) — **Done**
  - 0.6 Free deployment (ADR 0008): container image, compose demo profile,
    least-privilege database roles, guest logins, AI usage caps, nightly reset, CI image
    build + Trivy, Terraform AWS path validated in CI, gated deploy workflow
    — **In progress**: host chosen (Render free + Neon, the claims app in the measured
    **light** profile; `render.yaml`, `docs/deploy-render.md`); waiting on the owner's
    Render account for the first deploy

## Claims Onboarding (Spec 1)

Takes each new health plan client's claims extract from first file to go-live: AI
column mapping (headings only), privacy masking, versioned rules checked by code,
issue letters and resubmissions, and a four-eyes go-live sign-off. Rebuilds
[`claims-onboarding-platform`](https://github.com/rrvelmineti/claims-onboarding-platform)
on the shared platform. Synthetic claims data only.

- Status: **In progress**
- Build order: 1, 2, 3a, **4, 5, 6**, then 3b, 7, 8, 9 (decided 2026-11-28:
  privacy, AI mapping and rules before more file sources).
- Phases:

  1. **Multi-tenant data model** — **Done**
     - Tables in schema `claims` (Alembic, `tenant_id` on everything, composite
       `(tenant_id, id)` foreign keys): clients, data_dictionaries (versioned), files
       (status lifecycle), file_columns, mappings (suggested / approved / rejected,
       confidence, model, approver), rule_definitions (versioned, built-in vs
       analyst-built), rule_results, issue_letters, go_live_signoffs.
     - File status machine: received → masked → mapped → under_review → rules_run →
       issues_sent | ready_for_signoff → live; send-back under_review → mapped with a
       required reason; invalid transitions raise. ready_for_signoff only with zero
       blocker rule results. A rejected sign-off needs a reason and goes back to
       under_review (internal fix) or issues_sent (client resubmits). A corrected file
       is a new file with `previous_file_id`.
     - Roles: analyst maps and reviews; manager (admin) signs off; viewer read-only;
       four-eyes: whoever approved a file's mappings can't sign off its go-live.
     - Every state change writes to the audit log.
     - FastAPI app mounting auth, observability and guardrails; minimal endpoints to
       create a client, register a file, decide mappings, move status and sign off.
     - ADR 0009; [current state of the old app](../products/claims-onboarding/docs/current-state.md).
  2. **Synthetic data:** 10 client claims files with different headers and formats and
     planted errors, each with an answer key — **Done**
     - Dictionary v1: 12 fields + optional `paid_date`; 10 fictional clients (CSV, pipe,
       tab, .xlsx, latin-1, UTF-8 BOM, title lines + TOTAL footer), week 1 and week 2;
       client 1 = the original 2,000-row / 52-error sample with synthetic `Z` procedure
       codes.
     - Mapping and error keys per file, checked both ways; SHA-256 manifest; seeded into
       the demo tenant as `system:seed`; nightly reset clears and reseeds. ADR 0010;
       [data README](../products/claims-onboarding/data/synthetic/README.md).
  3. **Ingestion:** upload, SFTP drop and S3-compatible watch folder; duplicate and format
     checks
     - 3a. Upload: encrypted object storage, intake safety checks, format detection with
       per-client overrides, encrypted parsed rows, intake report (ADR 0011) — **Done**
     - 3b. SFTP drop and S3-compatible watch folders on the same `FileSource` interface
       — **Done**
       - Outbound-only `SftpSource` (host key pinned per source, checked before any
         password) and `S3Source`; per-client sources with sealed, write-only credentials;
         SSRF guard with `ALLOWED_SOURCE_HOSTS`; remote names sanitised and moves confined
         to the folder; idempotent ledger, partial-file check, `processed/` and
         `rejected/` moves, `poll` command and **Poll now**; source badge on every intake;
         local demo gets an SFTP server and a bucket (ADR 0016)
  4. **Privacy:** Presidio masking before any model call, `hipaa_safe_harbor` profile,
     privacy report per file — **Done**
     - Column classification with per-client corrections; format-preserving surrogates
       (no type labels in model context); year-only dates that keep their shape; a
       DB-enforced delete guard; `received -> masked` only with a privacy report (ADR 0012)
  5. **RAG mapping:** data dictionaries + approved mappings in pgvector; compare Gemini vs
     Groq (free tiers only) on accuracy, cost and speed — **Done**
     - Held-out clients 11-13 frozen first; heuristics (ported) + e5 retrieval (pgvector)
       + one model call per file, combined with calibrated confidence; abstains when unsure;
       approvals feed retrieval (ADRs 0013, 0014; results in
       `products/claims-onboarding/docs/mapping-results.md`)
  6. **Rules:** built-in claims rule library (ported from the old engine and its 52-error
     answer key) + no-code rule builder with AI-suggested rules — **Done**
     - Engine agrees with all 26 answer keys; as-of = received date; four-eyes builder;
       AI suggestions scored as hits / false positives / unverified (ADR 0015)
  7. **Integrations:** issue letters, Slack webhook, HubSpot free CRM sync, an automation
     flow, and a chat assistant ("what's blocking client X?") on our own gateway. The
     automation flow was delivered with GitHub Actions in 7a (a follow-up issue due in three
     business days); ADR 0017 records n8n and Power Automate as alternatives that fit when a
     team already runs them, with the signed webhook as the integration point. Power Automate
     / Copilot Studio / Azure OpenAI stay documented as the enterprise path unless a free
     developer tenant is available — **Done**
     - 7a. Issue letters (manager-approved, HTML and PDF, PII-gated), resubmission
       comparison, Slack and signed webhooks with an outbox, a GitHub Actions follow-up
       issue due in 3 business days (ADR 0017) — **Done**
     - 7b. HubSpot free CRM sync: one deal per client in an "Implementation" pipeline,
       one-way, counts and links only, default-deny per tenant, `crm setup` and
       `crm reconcile` (ADR 0018) — **Done**
     - 7c. "What's blocking client X?" assistant on our own gateway: facts first, the model
       routes a question to one of five read-only intents and words an answer from a fact
       sheet code built; every line must cite facts and every number must appear in them;
       writes, other organisations and off-topic are refused (ADR 0019; results in
       `products/claims-onboarding/docs/assistant-results.md`) — **Done**
  8. **Recurring feeds:** reapply approved mappings and rules to the next file, flag only
     changes: unchanged columns carry their approved mapping with no model call, drift in the
     schema and in the data goes to an exceptions queue with reasons, a clean file is accepted
     by the system (default-off per tenant), a manager accepts the rest under four-eyes (ADR
     0020; results in `products/claims-onboarding/docs/recurring-results.md`) — **Done**
     - Follow-up: a recurring-exceptions intent for the assistant (needs a fresh held-out set)
  9. **Showcase:** metrics dashboard, implementation kit, demo video, case study — **Done** except the video itself, which is recorded from [the script](demo-script.md) (ADR 0021): metrics screen, guest manager, results registry with a README-match test, implementation kit, case study, hosted-demo smoke walk, optional daily digest

## Before product 2

Claims is the only product with code, and it owns the root: the Dockerfile, `render.yaml`, the deploy
chain, the demo-database concurrency group, the Actions secrets and most of `scripts/` and `docs/`. Do these
before any second product gets code. The urgent part (path-gated CI, deploy and UI walk) is done: ADR 0028.

Status: **In progress** (path gates done; Rewards isolation, items 2 and 4, built in ADR 0029 and held as
PRs until the Claims demo recording is done; items 1 and 3 for Claims **deferred**, see below)

1. **Move the claims scripts and docs into `products/claims-onboarding/`.** *Deferred (2026-12-02, owner decision):
   it touches the live Claims deploy chain; Rewards does not need it.* Scripts: seed, smoke, reset,
   integration checks, Neon restore check, recovery drill, load test, OpenAPI export, header check, follow-up.
   Docs: case study, demo script and walkthrough, integration checks, backup and restore, recovery drill,
   load results, `openapi.json`, deploy docs, and the claims ADRs. Keep stubs or update every link; the
   Dockerfile, workflows, tests and `.github/claims-paths.txt` follow the move.
2. **Each product gets its own deploy unit.** *Built for Rewards (ADR 0029): `deploy-rewards`, `rewards-advisor-demo`.* Its own Dockerfile, Render service and live URL, deploy branch
   (`deploy-claims`, `deploy-querydesk`) and Neon database. No shared tables and no shared role grants: the
   bootstrap and `GRANTS` are per product, with their own app role and their own owner credentials. The
   claims URL stays `claims-onboarding-demo.onrender.com`; the existing service keeps its name and branch
   setting, or the change is made in Render at the same time as the workflow rename.
3. **Workflows get a product prefix.** *Deferred for Claims (2026-12-02, owner decision): Claims workflows, variables,
   secrets and the `demo-database` group keep their names. Rewards uses the prefixed names from the start
   (`rewards-deploy`, `REWARDS_*`, `demo-database-rewards`, `products/rewards-advisor/paths.txt`).* `claims-deploy`, `claims-ui-walk`, `claims-demo-reset`,
   `claims-integration-checks`, and so on; one concurrency group per product (`demo-database-claims`);
   variables and secrets prefixed per product (`CLAIMS_DEPLOY_ENABLED`, `CLAIMS_DEMO_BASE_URL`,
   `CLAIMS_NEON_OWNER_DATABASE_URL`, `QUERYDESK_*`, ...). Each product has its own path lists
   (`products/<name>/paths.txt`) for CI and deploy; `core/**` is on every product's lists. Required checks are
   updated at the same time.
4. **An import-boundary check in CI.** *Built: `scripts/check_import_boundaries.py` (ADR 0029).* Products import only `core`; `core` imports no product (the one
   exception today is a core test that reads the claims Render config). It fails the always-on `lint` job.
5. **Root README becomes the portfolio front page**, linking each product's demo, video and case study; the
   claims detail moves to the product README. Each product gets its own CHANGELOG section and its own ADR
   prefix, so concurrent work does not collide in single files.
6. **Free-tier limits that shape the above** (checked against the providers' current pages on 2026-12-02;
   re-check before relying on them, Neon's own pages disagree in places):
   - Render free web services: 750 free instance hours per workspace per calendar month, shared by all free
     services in the workspace; they spin down after 15 minutes without traffic and take about a minute to
     wake; when the hours run out every free service in the workspace is suspended until the next month.
     A few services that sleep when idle fit, but they share the pool and each has a cold start. Sources:
     [Render free-tier article](https://render.com/articles/platforms-with-a-real-free-tier-for-developers-in-2026),
     [Render community answer](https://community.render.com/t/confused-about-the-free-tier/19092/2).
   - Neon free plan: up to 100 projects, each with its own 100 CU-hours a month, 1 GB of storage (20 GB across
     all projects) and a 6-hour history window; compute scales to zero after 5 minutes. A database per product
     fits, each with its own owner role and secrets. Some Neon blog and docs pages show 0.5 GB, 50 CU-hours and
     10 projects, which look out of date. Sources:
     [Neon free-plan FAQ](https://neon.com/faqs/free-plan-limits-and-quotas),
     [Neon plans](https://neon.com/docs/introduction/plans).
   - Not provider limits but shared today: the free Gemini and Groq keys and their daily quotas, and one
     GitHub Actions minutes pool. Each product needs its own AI caps (and ideally its own keys) so one demo
     cannot spend another's allowance.

## Query Desk

Retrieval-augmented Q&A over a document knowledge base (Postgres + pgvector,
LangChain) with cited answers. Synthetic documents only.

- Status: **Not started**

## Rewards Advisor

Recommends the best card for a purchase from a tested rules engine, with explanations. The model never
calculates a reward. Rebuilds the old Streamlit optimiser
([current state](../products/rewards-advisor/docs/current-state.md)). Card terms are public product facts, each
with its issuer URL and the date checked; no personal data.

- Status: **In progress**
- Free tools only: Gemini and Groq through our gateway, no Bedrock or other paid calls.
- Phases:
  - 0. Own deploy unit: image, Render service, deploy branch, Neon database, `REWARDS_` settings,
    import-boundary check (ADR 0029) — **Done** (merged; not deployed: `REWARDS_DEPLOY_ENABLED` is unset until the owner sets up Neon and Render)
  - 1. Rules engine: one function for every reward number, 25 cards with sources and evidence, 52 hand-checked golden
    scenarios (ADRs 0030, 0031) — **Done** (merged)
  - 1b. Wallet optimiser: which cards to carry, ported from the old MILP onto the engine's reward function so
    there is one source of truth (ADR 0032). The old README sample reproduces; five hand-worked scenarios; the
    remaining five old tests ported. Assumes even spending across the year (stated in every response) —
    **In review** (PR open)
  - 2. Agent: Gemini tool calling through the gateway with Groq as fallback. The gateway has no tool calling
    today (its LangChain adapter says so), so this adds real tool calling for both providers as a `core/`
    change; a paid-provider allowlist test stays; every dollar figure in an answer must come from an engine
    result; card numbers typed by a user are blocked — **Not started**
  - 3. Card terms retrieval: LlamaIndex with a Pinecone free-tier index for card-term text, a deliberate second
    retrieval stack next to pgvector in Claims (ADR to explain it). Pinecone's free limits are checked on the
    day — **Not started**
  - 4. Statement spend: real monthly spend read from statements replaces the even-spend assumption of 1b, so
    monthly and quarterly caps and rotating categories use what was actually spent — **Not started**
  - 5. Leads: Salesforce Developer Edition, one-way, default-deny, synthetic leads only (the HubSpot pattern,
    ADR 0018) — **Not started**
  - 6. Showcase: UI, results, case study — **Not started**

## Meal Vision

Image-based meal analysis: identify food items and estimate nutrition.
Synthetic or openly licensed images only.

- Status: **Not started**
