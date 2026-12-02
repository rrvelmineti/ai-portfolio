# Target roles

Five roles this portfolio is meant to support, what each does, and which part of this repo is the evidence.
Only one product has code today: **Claims Onboarding** (`products/claims-onboarding`) on the shared platform in
`core/`. Query Desk, Rewards Advisor and Meal Vision are **planned** ([plan](../plan.md)); Rewards Advisor has
only a written note on the existing app it will port, and no code. Anything below marked *planned* is not built.

All data is synthetic. Numbers come from the committed results documents and carry their own caveats
(small held-out sets, one author): read [the case study's limits](../case-study.md) before quoting them.

Evidence for the claims below:

- Claims product: `products/claims-onboarding/` (code, tests, `docs/*-results.md`)
- Shared platform: `core/gateway`, `core/auth`, `core/observability`, `core/guardrails`, `core/common`, `core/demo`
- Implementation kit (discovery to hypercare templates): [`docs/implementation-kit/`](../implementation-kit/README.md)
- Live demo (free host, sleeps when idle): https://claims-onboarding-demo.onrender.com/ui

## 1. AI Implementation Engineer

**Day to day.** Takes a new customer from signed contract to a working AI feature in their environment. Reads the
customer's data and systems, builds the connectors and configuration, runs the model-backed steps with safeguards,
fixes what breaks during onboarding, and writes the runbook so the customer's team can operate it.

**Core skills and technologies.** Python, REST APIs and webhooks, SQL/PostgreSQL, Docker, CI/CD, LLM APIs with
fallbacks and cost tracking, structured output, PII handling, logging and monitoring, reading messy files.

**Typical implementation tasks (and where this repo does them):**

| Task | In this repo |
|---|---|
| Discovery | [Discovery questionnaire](../implementation-kit/01-discovery-questionnaire.md), [solution design](../implementation-kit/02-solution-design.md) (templates) |
| Data onboarding | Ten synthetic client files in different formats (CSV, pipe, tab, .xlsx, latin-1, BOM, title lines) with answer keys; upload, SFTP and S3-compatible watch-folder intake; format detection with per-client overrides |
| Integration | Signed webhooks with an outbox and retries, Slack webhook, one-way HubSpot sync (a deal per client), GitHub Actions follow-up |
| UAT | [UAT plan](../implementation-kit/05-uat-plan.md) (template); automated browser walk of the live demo |
| Go-live | Four-eyes manager sign-off in the app; [go-live checklist](../implementation-kit/06-go-live-checklist.md) |
| Evaluation | Held-out sets frozen before tuning; results published with their limits |
| Guardrails | Presidio masking before any model call; layered prompt-injection defence; approval gate |
| Client hand-off | [Runbook](../implementation-kit/07-runbook.md), [hypercare plan](../implementation-kit/08-hypercare-plan.md), [RACI](../implementation-kit/09-raci.md) |

**Proof.** Claims Onboarding end to end.

**Pitch.** "I took ten differently formatted client files to a signed-off go-live: masked before any model call,
mapped with a model that abstains when unsure, checked by rules, and handed off with a runbook."

**Caveat.** Templates in the implementation kit have not been used with a real customer.

## 2. AI Solutions Engineer

**Day to day.** Works before and during the sale: understands a prospect's problem, designs the solution, builds
demos and proofs of concept, answers security and integration questions, and explains trade-offs to technical and
non-technical people.

**Core skills and technologies.** Solution architecture, demo building, API and CRM integration, security and
privacy answers, cost estimation, clear writing and presenting.

**Typical implementation tasks:**

| Task | In this repo |
|---|---|
| Discovery | Questionnaire and solution design template; [case study](../case-study.md) |
| Data onboarding | Synthetic data with planted errors, so a demo is repeatable |
| Integration | HubSpot deal per client; signed webhook as the integration point (n8n / Power Automate recorded as alternatives in ADR 0017) |
| UAT | Guest logins for each role on the live demo; [demo script](../demo-script.md) and [walkthrough](../demo-walkthrough.md) |
| Go-live | Sign-off flow and checklist |
| Evaluation | Accuracy and cost per file published (an estimate at paid list prices; the demo pays nothing) |
| Guardrails | AI usage caps on the hosted demo; privacy report per file |
| Client hand-off | [Architecture](../architecture.md), [OpenAPI reference](../openapi.json), decision records |

**Proof.** The live demo, the case study and the demo script.

**Pitch.** "A live, role-based demo I can walk a prospect through in three minutes, with every number linked to
the document it came from, and written answers on privacy, cost and limits."

**Caveat.** The demo video is **planned** (not yet recorded; the script exists).

## 3. AI Implementation Analyst / Consultant

**Day to day.** The customer-facing, less code-heavy side of implementation: runs discovery workshops, writes the
data mapping and requirements, plans the project, coordinates UAT, tracks issues, and gets the client to sign off.

**Core skills and technologies.** Requirements and process mapping, data mapping specs, project planning, UAT
design, stakeholder communication, SQL and spreadsheets, understanding of AI limits.

**Typical implementation tasks:**

| Task | In this repo |
|---|---|
| Discovery | [Discovery questionnaire](../implementation-kit/01-discovery-questionnaire.md) |
| Data onboarding | [Data mapping spec template](../implementation-kit/03-data-mapping-spec-template.md); a versioned data dictionary; mapping approved by an analyst |
| Integration | Mapping of onboarding stages to a CRM pipeline ([ADR 0018](../decisions/0018-claims-hubspot-sync.md)) |
| UAT | [UAT plan](../implementation-kit/05-uat-plan.md); client issue letters listing what to fix and a before/after resubmission comparison |
| Go-live | [Go-live checklist](../implementation-kit/06-go-live-checklist.md); four-eyes sign-off |
| Evaluation | Rules agree with all planted errors (681 of 681 across 26 files) |
| Guardrails | Roles, four-eyes, audit log |
| Client hand-off | [Project plan](../implementation-kit/04-project-plan-template.md), [RACI](../implementation-kit/09-raci.md), [hypercare plan](../implementation-kit/08-hypercare-plan.md) |

**Proof.** The implementation kit plus the Claims workflow it describes.

**Pitch.** "I wrote the discovery-to-hypercare kit and ran the same process in a working product: map, review,
check, tell the client what to fix, sign off."

**Caveat.** Written from a synthetic project; no real client engagement.

## 4. Agentic AI Engineer (junior)

**Day to day.** Builds LLM features that decide, call tools and act, with limits: routing a request, calling
functions or APIs, checking the output, and failing safely. At junior level, works inside a design set by others.

**Core skills and technologies.** Python, LLM APIs, structured output, tool/function calling, LangChain, retrieval
and embeddings, evaluation, guardrails, tracing (LangSmith).

**Typical implementation tasks:**

| Task | In this repo |
|---|---|
| Discovery | Intent list for the assistant (five read-only intents) |
| Data onboarding | Retrieval over dictionaries and approved mappings in pgvector with local e5 embeddings (ADRs 0013, 0014) |
| Integration | Model gateway as the only way to call models (Gemini, Groq in use; other providers coded); LangChain adapter |
| UAT | Held-out question sets run once with a frozen prompt |
| Go-live | Default-off per tenant for system acceptance of clean recurring files |
| Evaluation | Routing 90% (Gemini) and 88.9% (Groq) on 10 and 9 held-out questions; 0 unsupported lines of 38 |
| Guardrails | Every answer line must cite facts and every number must appear in them; writes and off-topic refused |
| Client hand-off | [ADR 0019](../decisions/0019-claims-assistant.md), results page |

**Proof.** The "What's blocking client X?" assistant (`claims_onboarding/assistant`) and AI column mapping.

**Pitch.** "A model that routes a question to one of five read-only intents and words an answer from facts code
built, with every line cited and checked; it refuses writes."

**Caveat.** This is a constrained router, **not a general tool-calling agent loop**, and there is no MCP server or
client. A tool-calling agent is **planned** (see [skills map gaps](skills-map.md#gaps)).

## 5. AI Business Analyst

**Day to day.** Turns a business problem into clear requirements for AI features, defines how success is measured,
reviews outputs for quality, writes acceptance criteria and reports results to stakeholders.

**Core skills and technologies.** Requirements, metrics and evaluation design, SQL, data analysis, process
mapping, documentation, understanding of model risk and privacy.

**Typical implementation tasks:**

| Task | In this repo |
|---|---|
| Discovery | Questionnaire, solution design, [plan](../plan.md) with spec-style phases |
| Data onboarding | Data dictionary v1 (12 fields plus one optional), mapping spec template |
| Integration | CRM stage mapping |
| UAT | UAT plan with acceptance criteria |
| Go-live | Checklist and sign-off criteria |
| Evaluation | Results registry: a README table generated from the committed results documents, with a test that fails if they disagree; metrics screen in the app |
| Guardrails | Human-in-the-loop decisions (mapping approval, letters, sign-off); privacy report |
| Client hand-off | [Case study](../case-study.md), [accessibility notes](../accessibility.md), [AI use policy](../ai-use-policy.md) |

**Proof.** Results documents, the case study and the implementation kit.

**Pitch.** "Every claim in my README links to a results document, small samples and weaknesses are stated, and a
test fails if the two disagree."

**Caveat.** Honest limits are part of the pitch: PII recall on held-out text is 76.9% (50/65), and free-text names
are fully masked 70.8% to 84% of the time on an independent set depending on profile.
