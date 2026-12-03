# ai-portfolio

[![CI](https://github.com/rrvelmineti/ai-portfolio/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/rrvelmineti/ai-portfolio/actions/workflows/ci.yml)
[![coverage](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Frrvelmineti%2Fai-portfolio%2Fbadges%2Fcoverage.json)](https://github.com/rrvelmineti/ai-portfolio/blob/badges/coverage.json)

A new health plan client sends its first claims file with its own column names and unknown quality,
and onboarding can drag through rounds of send, find problems, resend. I built a product for that:
**claims onboarding takes a client's first claims file to go-live.** It masks personal data before any
model sees it, suggests how each column maps to a standard layout, and checks every row with
versioned rules. It then writes the client a letter listing what to fix, and it needs a second person
to sign off. After go-live, each weekly file reuses the approved mapping, and only what *changed*
reaches a person. Everything is synthetic data, and every number below links to the document it came
from.

I built it as the first of four products on one shared platform (auth and audit, a model gateway,
guardrails, observability). **Only claims onboarding is built.** Query Desk, Rewards Advisor and Meal
Vision are planned and not started ([plan](docs/plan.md)).

- **Live demo:** https://claims-onboarding-demo.onrender.com/ui (free host, sleeps when idle: the
  first visit takes about a minute to wake)
- **Case study (one page):** [docs/case-study.md](docs/case-study.md)
- **Implementation kit** (what a real rollout would use): [docs/implementation-kit/](docs/implementation-kit/README.md)
- **Demo video:** _link to be added after recording_; the 3-minute script is
  [docs/demo-script.md](docs/demo-script.md)

## Try it in two minutes

The sign-in card on the demo lists the guest logins (tenant `demo`). `demo-viewer` reads,
`demo-analyst` maps and checks, `demo-manager` makes the manager decisions (it can't manage users,
sources or subscribers), and `demo-reviewer` is a second analyst. The admin account is private
([ADR 0021](docs/decisions/0021-showcase-and-guest-manager.md)).

1. **Home**: sign in as `demo-analyst`. The numbers on the home screen are read from the committed
   results, not typed.
2. **Intake**: download a sample file from the *Sample files* card, create the client it names and
   upload it. See the privacy report: columns and counts, never values.
3. **Mapping**: ask for AI suggestions (a few free-tier calls; capped) and approve them.
4. **Rules**: run the rules. The failures become a letter to the client; open the story's
   Cedar Valley file to see one, and upload the corrected sample to see the comparison.
5. **Sign-off**: sign in as `demo-manager`. Sign off Harborview Health Plan's file. Try the same as
   `demo-analyst` first and see it refused: sign-off is for managers, and never for someone who
   approved the file's mappings.
6. **Exceptions**: Bluewater's weekly files. One was accepted by the system with no person; one
   has a new column and waits for an analyst, then a manager.
7. **Metrics**: live counts beside the evaluation results, each with its source.

Limits: 15 AI calls per guest a day, 60 a day for everyone and 1,500 a month. Data is reset every
night. Host and profile: [docs/deploy-profiles.md](docs/deploy-profiles.md),
[ADR 0008](docs/decisions/0008-free-deployment.md).

## Architecture

```mermaid
flowchart LR
  client["Client's claims file<br/>upload, SFTP or S3 folder"] --> intake
  subgraph app["Claims onboarding app (FastAPI)"]
    intake["Intake<br/>safety checks, parse,<br/>encrypt"] --> mask["Masking<br/>default-deny PII"]
    mask --> map["Mapping<br/>heuristics + retrieval + 1 model call<br/>analyst approves"]
    map --> rules["Rules<br/>versioned, run on every row"]
    rules --> letter["Issue letter<br/>manager approves"]
    rules --> signoff["Sign-off<br/>second person"]
    signoff --> live(["Live"])
    live --> recur["Recurring files<br/>carry mapping, check drift,<br/>only changes to a person"]
  end
  subgraph platform["Shared platform"]
    gw["Model gateway<br/>PII masking, caps, call records"]
    auth["Auth, roles, tenants, audit"]
    obs["Observability<br/>llm_calls, metrics"]
  end
  map --> gw
  rules -. suggestions .-> gw
  gw --> models["Free-tier models<br/>Gemini, Groq"]
  app --> auth
  gw --> obs
  letter --> out["Slack, webhooks,<br/>HubSpot stage"]
  signoff --> out
  app --> db[("Postgres + pgvector")]
```

Request path and deployments in [docs/architecture.md](docs/architecture.md).

## Results

The table below is generated from the committed results documents by `scripts/render_results.py`, and
a test fails if the table and those documents disagree. The data is synthetic, the held-out sets are
small and I'm the only author, so read the [case study's limits](docs/case-study.md) before the numbers.

<!-- results:begin -->
| Measure | Result | Basis | Source |
|---|---:|---|---|
| Mapping accuracy on suggestions (held-out) | **100%** | 97 held-out columns; 3.1% left for a person | [mapping-results.md](products/claims-onboarding/docs/mapping-results.md) |
| Wrong and confident (held-out) | **0** | of 97 held-out columns | [mapping-results.md](products/claims-onboarding/docs/mapping-results.md) |
| Mapping accuracy, hosted demo profile (held-out) | **100%** | 97 held-out columns; 1% left for a person | [mapping-results-light.md](products/claims-onboarding/docs/mapping-results-light.md) |
| PII columns left unmasked (column level) | **0 of 208** | 158 development + 50 held-out columns, default-deny masking; a column-level measure, not about names inside free text | [mapping-results.md](products/claims-onboarding/docs/mapping-results.md) |
| PII recall, development set | **99.5% (961/966)** | all entity types combined; the set the detectors were tuned on | [guardrails-results.md](docs/guardrails-results.md) |
| PII recall, held-out set | **76.9% (50/65)** | all entity types combined; unseen text, much smaller | [guardrails-results.md](docs/guardrails-results.md) |
| Free-text names caught, light profile (our own held-out set) | **73.7% (held-out v2)** | PERSON recall on unseen text with the 512 MB model; 95.6% on the development set; the full profile reaches 78.9% | [deploy-profiles.md](docs/deploy-profiles.md) |
| Free-text names fully masked, light profile (independent set) | **70.8% (386/545)** | a public Apache-2.0 synthetic set not written by this project; a partly masked name is a miss; 25.3% of 150 clean documents falsely flagged | [independent-names-results.md](docs/independent-names-results.md) |
| Free-text names fully masked, full profile (independent set) | **84% (458/545)** | a public Apache-2.0 synthetic set not written by this project; a partly masked name is a miss; 12.7% of 150 clean documents falsely flagged | [independent-names-results.md](docs/independent-names-results.md) |
| Planted data errors found by the rules | **681 of 681** | across 26 files; 0 files disagree | [rules-results.md](products/claims-onboarding/docs/rules-results.md) |
| Assistant routing, held-out (Gemini) | **90%** | 9 of 10 questions routed correctly | [assistant-results.md](products/claims-onboarding/docs/assistant-results.md) |
| Assistant routing, held-out (Groq) | **88.9%** | 8 of 9 questions routed correctly | [assistant-results.md](products/claims-onboarding/docs/assistant-results.md) |
| Unsupported or invented lines shown (held-out) | **0** | of 38 model-worded lines; unsupported-number rate 0% | [assistant-results.md](products/claims-onboarding/docs/assistant-results.md) |
| Planted changes detected in recurring files | **24 of 24** | 20 in the week-2 files, 4 in the frozen files | [recurring-results.md](products/claims-onboarding/docs/recurring-results.md) |
| Files with a planted change that were auto-accepted | **0** | of 14 files with planted changes | [recurring-results.md](products/claims-onboarding/docs/recurring-results.md) |
| Clean recurring files auto-accepted | **3 of 3** | plus the near-limit file (rows x1.8): 1 of 1 | [recurring-results.md](products/claims-onboarding/docs/recurring-results.md) |
| Estimated AI cost per file at paid rates | **$0.0021** | mapping suggestions only, 1830 input and 602 output tokens at Gemini 3.5 Flash-Lite list price (as of 2026-11-30); an estimate, the demo pays nothing | [prices.json](products/claims-onboarding/docs/prices.json) |
| Estimated AI cost per 1,000 rows at paid rates | **$0.0038** | the same estimate spread over 536 rows, the mean of the frozen recurring files; an estimate | [prices.json](products/claims-onboarding/docs/prices.json) |
<!-- results:end -->

The cost figures are estimates at paid list prices ([`prices.json`](products/claims-onboarding/docs/prices.json)).
The demo itself runs on free tiers.

## Repository

- **API reference:** [`docs/openapi.json`](docs/openapi.json) (OpenAPI 3, generated by
  `scripts/export_openapi.py`; a test fails if it drifts from the app)
- Working rules and stack: [`CLAUDE.md`](CLAUDE.md)
- Phase plan and status: [`docs/plan.md`](docs/plan.md)
- Changes: [`docs/CHANGELOG.md`](docs/CHANGELOG.md)
- Decisions: [`docs/decisions/`](docs/decisions/)

## More ways to run it

The platform demo (AI questions with PII masking and injection blocking) isn't hosted, so run it
locally:

```bash
docker compose --profile demo up --build   # then open http://127.0.0.1:8080/
```

The guest logins are the same four as above (tenant `demo`): `demo-viewer`, `demo-analyst`,
`demo-reviewer` and `demo-manager`. Their passwords are shown on the demo's landing page. The admin
account is not public (ADR 0021 explains the guest manager).

To see what it does, ask the AI a question containing a (synthetic) name or email and watch it get
masked before the model sees it. Try a prompt injection and see it blocked. Request a refund as one
guest and approve it as another.

The limits are 15 AI calls per guest a day, 60 a day for everyone and 1,500 a month. After that you'll
see "Demo limit reached" and when it resets. The first AI call takes a few seconds more while the
guardrail models load.

**Claims onboarding walkthrough, locally (full profile, one command):** `bash scripts/demo_up.sh` (or
`scripts\demo_up.ps1` on Windows) opens http://127.0.0.1:8081/ui with a ready-made story.
Click path and logins: [docs/demo-walkthrough.md](docs/demo-walkthrough.md).

## Quick start

```bash
uv sync
uv run pre-commit install
uv run pytest
```

All data in this repository is synthetic. Secrets are supplied via environment
variables only: see `.env.example`.
