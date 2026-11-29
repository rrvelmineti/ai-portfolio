# 0008. Free public demo deployment (Render free, light profile) and the AWS production path

- Status: Accepted. Hosting decided 2026-11-29: **Render free + Neon**, running the
  claims onboarding app in the **light** profile (see "Hosting"). Not deployed yet: the
  owner creates the Render account (`docs/deploy-render.md`).
- Date: 2026-11-27 (hosting updated 2026-11-29)

## Context

Recruiters should be able to open a live demo of the platform. Hard rule from the owner:
**no paid services and no credit card anywhere.** If something needs a card, stop.

What the demo has to run:
- the auth app with the guardrails as built and measured: spaCy `en_core_web_lg` for PII
  and the guard-small ONNX classifier for prompt injection;
- about 1.45 GB peak memory, measured locally with both models loaded.

Free tiers changed in 2026 (checked on vendor pages on 2026-11-27):

| Host | Card? | Fits about 1.5 GB? | Note |
|---|---|---|---|
| Hugging Face Spaces (Docker) | — | — | **Docker Spaces now need a paid plan** |
| Koyeb | **Yes** ($29 hold since Feb 2026) | no (512 MB) | |
| Fly.io | **Yes** for the free allowance | — | trial machines stop after 5 min |
| Google Cloud Run | **Yes** (billing account) | yes | no hard cap; overage is billed |
| Render free | No | **no (512 MB)**; the **light profile** fits (349 MB) | sleeps after 15 min, about 1 min to wake; **chosen** |
| Leapcell Hobby | No | **yes (up to 4 GB serverless)** | sign-up failed for the owner (2026-11) |

Database: **Neon Free** (no card, never paused for inactivity, scales to zero after
5 minutes and resumes in under a second, pgvector on every plan; over-quota suspends
compute until next month, never bills). Supabase pauses idle projects after a week and
Render's free Postgres expires after 30 days.

## Decision

### Hosting: Render free, light profile (decided 2026-11-29)

**Why not Leapcell:** its GitHub sign-up kept failing for the owner, so the spike never
ran. The approved fallback became the choice, with a measured profile instead of the
"lite" guess.

- **Host:** Render's free web service (512 MB, 0.1 CPU, no card).
  - It sleeps after 15 minutes without traffic and takes about a minute to wake.
  - 750 free instance-hours a month per workspace; a sleeping service doesn't use them.
  - No persistent disk and no pre-deploy command on the free plan.
- **Database:** Neon Free, as before. Render's own free Postgres expires after 30 days.
- **App:** only the **claims onboarding app** (the walkthrough) is hosted for now. The
  platform demo app (`/demo/ask`) stays local.
- **Config:** `render.yaml` (a Blueprint) builds the repository's Dockerfile from the
  `deploy` branch with `RUNTIME_PROFILE=light`.
  - Render passes environment variables to the Docker build as build args.
  - There's no host start command: the image's exec-form `CMD` runs
    `scripts/start_runtime.sh`, and `START_APP=claims` makes it start the claims app on
    Render's `$PORT`. A quoted `sh -c '...'` `dockerCommand` reached the container with
    its quotes still on and exited 127, so nothing is left for the host to parse.
  - The health check is `/healthz`.

**The light profile.** Same code, chosen by environment variables, because 512 MB can't
hold the full profile. Measured under a hard 512 MB limit:
- the full profile is killed at the Mapping step, peaking at 1.89 GB without the limit;
- the light profile peaks at **349 MB** over the whole click path, a free-text upload and
  AI rule suggestions.

| Setting | Light | Full |
|---|---|---|
| Mapping retrieval | Gemini `gemini-embedding-2` at 384 dims, through the gateway (`MAPPING_EMBEDDER=gemini`) | local e5-small |
| Injection, second layer | the LLM classifier (`demo-free`) on **every** chat input the rules don't block (`GUARD_LLM_CLASSIFIER_SCOPE=all`) | the local guard-small classifier |
| PII NLP model | spaCy `en_core_web_sm` | `lg` |
| Free-text claim columns | **masked entirely** (`CLAIMS_FREE_TEXT=mask`) | scanned |

**Trade-offs, measured** (all numbers: [docs/deploy-profiles.md](../deploy-profiles.md)):

| Measure | Full | Light |
|---|---:|---:|
| Mapping on held-out clients: accuracy | 100% | 100% |
| Mapping on held-out clients: wrong-confident | 0 | 0 |
| Injection, unseen held-out set: attacks detected | 29/40 | 22/40 |
| Injection, unseen held-out set: harmless blocked | 2/40 | 5/40 |
| Injection, public deepset set | 24/60 | 26/60 |
| PERSON recall, held-out v1 | 89.3% | 71.4% |
| PERSON recall, held-out v2 | 78.9% | 73.7% |

- **LLM classifier variant:** the specified variant (borderline inputs only) caught 6/40
  and 6/60, so the owner chose the "every chat input" variant.
- **Cost of that variant:** one extra model call per chat message. Those calls count
  against the demo's call and token caps (`ai_platform_demo.metering`, via a gateway
  `before_call` hook).
- **Products can opt out:** a product's own fixed instruction line can skip the LLM
  classifier with `trusted_instructions` (the claims mapping and rule-suggestion prompts).
  Rules still scan it, and untrusted content is fenced and flagged as before.
- **Free-text columns:** masked entirely in light because `sm` would miss names in them.
  Claims files then never rely on spaCy.

**What the live site says.** It never overstates these numbers:
- the home page's footnote says the demo runs the light profile and links to
  `/ui/profiles`, the comparison table;
- its mapping numbers are the light run's own
  (`products/claims-onboarding/docs/mapping-results-light.json`).

**Two bugs found while measuring, both fixed:**
- **Classifier budget:** the optional LLM injection classifier had a 100-token budget.
  Groq `gpt-oss-20b`, behind `fast`, spent it reasoning and returned no JSON, so the guard
  blocked. It now has 600 tokens and a configurable alias.
- **Embedding outage:** a gateway embedding failure made mapping return a 500. Retrieval
  now steps aside, like a failed model call, and says "retrieval unavailable".

**Known limits on the hosted demo:**
- **Raw uploads** live in `/tmp` and are lost when the service sleeps or redeploys. The
  parsed rows stay, encrypted, in Neon. The hosted raw store is still open (ADR 0011).
- **The go-live step:** visitors can't approve it. Sign-off is manager-only, and the
  manager login stays private; visitors see the refusal.
- **Rate limits:** Render's proxy ranges aren't published, so `TRUST_PROXY_HEADERS` stays
  off. All visitors share the proxy's address for the per-IP AI limit, which is stricter,
  not looser.
- **No keep-alive pings:** they break Render's acceptable-use policy.

### What runs where

```
visitor ─HTTPS─▶ host proxy ─▶ demo app (container, non-root, read-only except /tmp)
                                 │  connects as ai_portfolio_app (restricted)
                                 ▼
                               Neon Postgres ◀── GitHub Actions (owner role):
                                                  migrate, bootstrap role, seed,
                                                  nightly reset
```

- **One build script** (`scripts/build_runtime.sh`) for the Dockerfile and any host
  build command: `uv sync --frozen` without dev tools, plus the verified guard-model
  download. Models are baked in, not downloaded at startup.
  - Full image: 2.56 GB uncompressed.
  - `RUNTIME_PROFILE=light` installs spaCy `sm` and no local models: 267 MB compressed.
- **Startup is cheap:**
  - no migrations at startup (`RUN_MIGRATIONS_ON_START` is for local use only);
  - spaCy and the classifier load lazily, on the first AI call, so health checks,
    crawlers and logins don't pay for them;
  - `/robots.txt` disallows everything and every response carries
    `X-Robots-Tag: noindex, nofollow`.

### Database roles

| Role | Used by | Can |
|---|---|---|
| **Owner** (e.g. `neondb_owner`) | CI only (`NEON_OWNER_DATABASE_URL` Actions secret) | migrations, `scripts/migrate_and_bootstrap.py`, seeding, the nightly reset |
| **`ai_portfolio_app`** | the running app | exactly `ai_platform_demo.roles.GRANTS`: no DDL, no TRUNCATE, no DELETE anywhere; on `auth.audit_log` only SELECT and INSERT |

- The bootstrap is idempotent. It rotates the password from `APP_DB_PASSWORD`, and it
  **refuses to run if any table lacks an explicit privilege decision**.
- Tests on a real Postgres prove the app role gets "permission denied" on UPDATE, DELETE
  and TRUNCATE of the audit log, even with the retention flag set.

### Audit retention policy

The audit log stays append-only for the app, always. The demo can't grow without bound,
so:

- **Only the owner role** may delete audit rows, and only rows **older than 7 days**, and
  only inside a transaction that sets `ai_portfolio.audit_retention = 'on'`. All three
  are enforced by the audit trigger (auth migration 0002).
- UPDATE and TRUNCATE remain blocked for every role, owner included.
- The nightly reset prunes **demo-tenant** rows older than 7 days and then writes a
  `demo.reset` audit row with the counts of what it removed. Other tenants' rows are
  never touched.

### Guest logins and the nightly reset

- **Seeded guests:** `demo-viewer`, `demo-analyst` and `demo-reviewer`. The landing page
  shows their passwords, which come from host settings.
- **The demo admin stays private:** the landing page code never reads
  `DEMO_ADMIN_PASSWORD`, and the hosted app isn't given it; only CI holds it, for
  seeding.
- **Tests prove** that guests get 403 on creating or listing users, changing roles
  (including their own) and tenants, and that no response (`/`, `/docs`, `/openapi.json`,
  `/metrics`, `/auth/me`, `/demo/ask`, errors) contains the JWT secret, provider keys, the
  database password or the admin password.
- **The nightly reset** (`scripts/reset_demo.py`, owner role, one transaction):
  - deletes the demo tenant's approvals, AI-call records, refresh tokens and any users
    not in the seed;
  - restores the seeded users' passwords, roles, active flag and lock state;
  - deletes **earlier days'** usage counters but keeps today's and the month's, so a
    reset never gives back AI calls;
  - prunes audit rows (above).

### Abuse and cost protection

- **Login:** rate limited per client IP (existing). AI calls: limited per user and per
  IP (`DEMO_AI_RATE_LIMIT`, 5 a minute).
- **Caps** in Postgres (`demo.ai_usage`), so they survive cold starts:

  | Cap | Default |
  |---|---|
  | per guest, per UTC day | 15 |
  | all users, per UTC day | 60 |
  | all users, per UTC month | 1,500 |

  - The caps sit below the host's quota, so visitors see **"Demo limit reached … It
    resets at …"** (HTTP 429 with `Retry-After`) and not the host's 429.
  - A call is counted **before** the model call, so failures count too: the compute is
    spent either way.
  - **Daily token budget per provider** (added after Phase 6):
    - Gemini 500,000 and Groq 180,000 tokens per UTC day, overridable with
      `DEMO_AI_TOKENS_DAILY_GEMINI` and `DEMO_AI_TOKENS_DAILY_GROQ`;
    - checked against an estimate before each call; a provider without budget is skipped,
      and when none has any the visitor gets "Demo limit reached" before a provider can
      answer HTTP 429;
    - the tokens actually used (input + output) are counted after the call.
    - Groq's free tier allows 200,000 tokens a day for `gpt-oss-120b`; the Phase 6
      evaluation hit that limit.
- **Free providers only:** the `demo-free` alias is Gemini 3.5 Flash-Lite, then Groq
  `gpt-oss-120b`. Flash-Lite answered reliably while full Flash returned 503s, and its
  free quota is the larger one. A test fails if a
  paid provider is ever added to it, and another proves a Gemini/Groq outage returns 503
  rather than falling back to Anthropic or OpenAI. No paid keys are given to the host.
  Gemini's free tier may use prompts to improve Google's products. That's acceptable only
  because all demo data is synthetic and PII is masked before any provider sees it.
- **Client IP for rate limits:**
  - `X-Forwarded-For` is honoured only when the TCP peer is in `TRUSTED_PROXY_CIDRS`;
  - the client is the right-most address not in those ranges, so a visitor can't fake
    an IP to dodge rate limits;
  - Render doesn't publish its proxy ranges, so `TRUST_PROXY_HEADERS` stays off, and all visitors share the proxy's address for rate
    limiting, which is stricter, not looser.

### CI/CD

- **Every PR and main** (`ci.yml`):
  - lint, types and tests;
  - **image build plus Trivy**, failing on CRITICAL vulnerabilities that have a fix;
  - a container smoke test (non-root, `/healthz`, robots);
  - compose config validation;
  - **Terraform validation**.
  - Third-party actions are pinned to commit SHAs. Trivy's action had tags hijacked
    earlier in 2026.
- **`deploy.yml`:** off until the repository variable `DEPLOY_ENABLED` is `true`. It
  runs after CI passes on main and never runs for PRs:
  1. migrate, bootstrap, seed the guests and the claims walkthrough story, with the owner
     secret;
  2. move the `deploy` branch, which Render builds from, to the tested commit;
  3. smoke-check `/readyz`, a guest login and `/summary` (`scripts/smoke_check.py`,
     `SMOKE_APP=claims`). It waits until `/summary` reports the new commit (Render's
     `RENDER_GIT_COMMIT`) and the `light` profile;
  4. if the check fails, move `deploy` back.
- **`demo-reset.yml`:** nightly at 03:17 UTC, off until `DEMO_RESET_ENABLED` is `true`.
  It also rebuilds the walkthrough story, and it shares a concurrency group with
  deploys.

### AWS production path

`infra/terraform` holds the production design, validated in CI (fmt, validate, tflint,
checkov) and **never applied**:
- VPC across two named AZs;
- ECR;
- RDS Postgres 16 (TLS, KMS, Multi-AZ, RDS-managed owner secret);
- Secrets Manager entries whose values are set outside Terraform;
- ECS Fargate (non-root, read-only root filesystem) behind an HTTPS ALB with WAF.

**What changes for production:**

| | Free demo | AWS |
|---|---|---|
| Compute | Render free, one 512 MB instance that sleeps, light profile | always-on tasks (≥ 2), no cold starts; models could load eagerly at startup |
| Database | Neon free, scale to zero, 0.5 GB | RDS Multi-AZ, backups, deletion protection |
| Secrets | host settings and Actions secrets | Secrets Manager plus KMS, injected at task start |
| Edge | host's proxy | ALB + WAF (managed rules, per-IP rate limit); `TRUSTED_PROXY_CIDRS` = VPC range |
| Models | free tiers only (Gemini, Groq) | any gateway alias, including paid ones, with real cost tracking |
| Rate limits | in-memory (one instance) | a shared store (Redis) once there are several tasks |
| Deploys | move a branch, then smoke check | image digest to ECS, circuit breaker with rollback |

## Consequences

- **Total cost is $0** and nothing can bill: every free tier involved stops at its quota.
- **Visitors may wait:**
  - waking a sleeping Render service takes about a minute;
  - after that, the app starts in about 3 s;
  - the first mapping call takes about 11 s (embeddings plus one model call).
- **The hosted demo is weaker than the published full-profile guardrail numbers**, and
  says so (above).
- **Two switches to flip once Render is set up:** `DEPLOY_ENABLED` and
  `DEMO_RESET_ENABLED`, plus `DEMO_BASE_URL` (steps in `docs/deploy-render.md`).
- **Secret rotation:** provider keys, `JWT_SECRET` and `APP_DB_PASSWORD` are rotated by
  hand. Update the Actions secret and host setting, then redeploy; the bootstrap applies
  a new app-role password. Rotating `JWT_SECRET` logs everyone out.
