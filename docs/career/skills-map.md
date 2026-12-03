# Skills map

What each skill is for, where this repo proves it, and how far along it is. Status values: **built** (code and
tests in the repo), **in progress**, **planned** (not built). Evidence is limited to what is committed; numbers link
to their results documents and are on synthetic data with small held-out sets. Role names refer to
[target-roles.md](target-roles.md).

| Skill / technology | Why it matters for these roles | Where it's proven (product, folder, metric) | Status |
|---|---|---|---|
| LLM APIs and model gateway | Implementation work needs fallbacks, retries, cost tracking and one place to apply policy | Platform, `core/gateway`: provider registry (Gemini, Groq used in the demo; Anthropic, OpenAI, Azure OpenAI, Bedrock adapters present), routing, fallback, retries, cost, LangChain adapter ([ADR 0002](../decisions/0002-model-gateway.md)). Estimated cost per file $0.0021 at paid list price ([prices.json](../../products/claims-onboarding/docs/prices.json)) | **built** (live use limited to the free Gemini and Groq tiers) |
| RAG and vector databases | Grounding answers in a customer's own documents | Claims, `claims_onboarding/mapping`: dictionaries and approved mappings in pgvector, local e5 embeddings; 100% suggestion accuracy on 97 held-out columns, 3.1% left for a person ([mapping-results.md](../../products/claims-onboarding/docs/mapping-results.md), [ADR 0014](../decisions/0014-mapping-embeddings.md)). Retrieval over column headings, not document Q&A | **built** for mapping; document RAG with citations is **planned** (Query Desk) |
| Tool-calling agents | Core of agentic roles | Claims, `claims_onboarding/assistant`: model routes to one of five read-only intents, answer worded from a fact sheet; 90% (Gemini) / 88.9% (Groq) routing on a 10 / 9-question held-out set ([assistant-results.md](../../products/claims-onboarding/docs/assistant-results.md)). A constrained router, not an open tool-calling loop | **in progress** (router built; no general agent loop) |
| MCP (Model Context Protocol) | Common way to expose tools and data to agents | Nothing in the repo | **planned** |
| LLM evaluation | Proves a feature works and shows where it does not | Held-out sets frozen before tuning for mapping, assistant, recurring feeds and guardrails; results registry generated into the README with a drift test; `eval/`. Rules: 681 of 681 planted errors found; recurring: 24 of 24 changes detected, 0 of 14 changed files auto-accepted | **built** |
| Guardrails and prompt-injection defence | Customers ask what stops a model being hijacked | Platform, `core/guardrails/.../injection`: layered rules plus a local classifier, output link blocking, canary. Dev set 35/35; unseen v2 29/40 (72.5%) with 3/40 benign flagged; public deepset test 24/60 (40.0%) ([guardrails-results.md](../guardrails-results.md)). Weak on public attacks: a layer, not a guarantee | **built** (detection is partial; stated) |
| PII masking | Regulated data must not reach a model | Platform, `core/guardrails/.../pii` (Presidio, Safe Harbor mode); Claims, `claims_onboarding/privacy`: column-level default-deny masking, 0 of 208 PII columns left unmasked; held-out free-text PII recall 76.9% (50/65); independent names set 70.8% (light) / 84% (full) fully masked ([README results](../../README.md#results)) | **built** (free-text recall is limited; stated) |
| Human-in-the-loop review | Safe AI rollouts keep a person accountable | Platform, `core/guardrails/.../approvals`; Claims: analysts approve mappings, manager signs off, four-eyes rule, manager-approved letters, exceptions queue for recurring feeds | **built** |
| FastAPI and APIs | The usual implementation surface | Claims and platform: FastAPI app, auth, OpenAPI reference ([openapi.json](../openapi.json), drift test) | **built** |
| PostgreSQL | Customer data, audit, state machines | Claims: multi-tenant schema with Alembic migrations, composite tenant keys, append-only audit with hash chain and verify command ([ADR 0027](../decisions/0027-integrity-recovery-and-load.md)); least-privilege roles | **built** |
| Docker | Packaging a deployable unit | Root `Dockerfile`, `docker-compose.yml` with demo profile, image build and Trivy scan in CI | **built** |
| CI/CD | Reliable, repeatable delivery | `.github/workflows/ci.yml`: lint, mypy, test matrix, coverage gate of 80%, browser tests, image build; path-gated deploy ([ADR 0028](../decisions/0028-path-gated-ci-and-deploy.md)) | **built** |
| Cloud deploy | Getting it running somewhere real | Claims runs on Render free tier with Neon Postgres ([deploy-render.md](../deploy-render.md)); gated deploy workflow and post-deploy walk. AWS Terraform in `infra/terraform` is validated in CI (fmt, validate, tflint) but **not applied** | **built** (free host); AWS **in progress** (validated only) |
| CRM integrations (HubSpot, Salesforce) | Implementation teams connect AI work to the customer's CRM | HubSpot: Claims, `claims_onboarding/crm`, one-way deal-per-client sync, live idempotence check passed 2026-12-01 ([integration-checks.md](../integration-checks.md), [ADR 0018](../decisions/0018-claims-hubspot-sync.md)). Salesforce appears only as a documented equivalent in the ADR | HubSpot **built**; Salesforce **planned** |
| Webhooks | Standard way to connect systems | Claims, `claims_onboarding/notify`: HMAC-signed outbound webhooks, outbox, lease to stop double sends, reference receiver; signed webhook and GitHub dispatch checks passed; Slack webhook coded but its live check was skipped (not configured) | **built** (Slack live check not run) |
| Observability | Debugging and cost control in production | Platform, `core/observability`: request IDs, JSON logs with redaction, `llm_calls` table, optional LangSmith, Prometheus metrics, health, Sentry hooks; load test 20 users, 10 minutes, 0 failures ([load-test-results.md](../load-test-results.md)) | **built** |
| Implementation documents | Most of the job is documents the customer can use | [`docs/implementation-kit/`](../implementation-kit/README.md): discovery questionnaire, solution design, mapping spec, project plan, UAT plan, go-live checklist, runbook, hypercare plan, RACI. [Case study](../case-study.md). Templates, not used with a real customer | **built** (as templates) |

## Gaps

Skills the target roles ask for that no project proves yet, and the phase that would close each. Query Desk,
Rewards Advisor and Meal Vision have no code, and their phases have not been planned in detail, so "closes it"
below is the intent in [plan.md](../plan.md), not a commitment.

| Gap | Why it matters | Phase that would close it |
|---|---|---|
| MCP server or client | Named in many agentic job posts | No phase has it yet. Best fit: a tool layer for Query Desk or the Claims assistant; needs adding to the plan |
| General tool-calling agent with an action loop, tool allowlist and step limits | Agentic Engineer core skill | Not in an existing phase. The guardrails package already has a tool allowlist and approval gate to build on; add to the Query Desk plan |
| Document RAG with citations over a corpus | Most common AI implementation ask | **Query Desk** (pgvector, LangChain, cited answers) |
| Salesforce integration | Common enterprise CRM | No phase. Documented only; a sandbox sync mirroring the HubSpot design would close it |
| Evaluation of retrieval quality and answer faithfulness on documents | Needed for RAG projects | **Query Desk** |
| Vision / multimodal models | Appears in some solutions roles | **Meal Vision** |
| Optimisation and recommendation logic with explanations | Analyst-style roles | **Rewards Advisor** (port of the existing optimiser; not started) |
| Applied cloud deploy on AWS | Many customers run on AWS | Phase **0.6** (Terraform path is validated in CI, never applied) |
| Demo video | Faster for recruiters than reading | **Claims phase 9** (the only open item; script exists) |
| Real customer engagement or user feedback | Templates are untested on a live project | None; needs an outside pilot |
