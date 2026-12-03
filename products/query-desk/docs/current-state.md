# Query Desk: current state of the existing CSV review code

The source is [`rrvelmineti/claims-onboarding-platform`](https://github.com/rrvelmineti/claims-onboarding-platform)
(last pushed 2026-11-20). That repository is mostly the old claims onboarding app, which Spec 1 rebuilds in
[`products/claims-onboarding`](../../claims-onboarding/docs/current-state.md). It also holds a second, smaller thing
that was called **Query Desk**: an upload-only CSV format review with an optional, grounded "what should I check
next" helper. This note records what that code does, what the Query Desk product can reuse and what it drops.
**No code has been copied yet.** Each piece is ported in the Query Desk phase that needs it (see
[`docs/plan.md`](../../../docs/plan.md)).

A naming warning: the old repository's Streamlit pages say "Query Desk" in their masthead, but they do **not**
answer questions over a document base. They validate a CSV and explain findings from 14 short runbooks. The
Query Desk product in this portfolio is retrieval-augmented question answering with cited answers, so the
overlap is in the patterns (grounding, citation checks, bounded agent), not in the feature.

## What the existing code is

| Piece | Where (old repository) | What it is |
|---|---|---|
| CSV format review | `orders_assistant/csv_check.py` (225 lines) | Deterministic validation under column rules a person confirms: 7 types (whole number, integer, number, text, identifier, date, boolean) plus "not checked". Limits: 20 MB, 100,000 records, 200 columns, 5,000 findings kept. Each finding carries the physical line, column, entered value, expected format, a code and a suggestion. Status is one of `incomplete`, `issues_found`, `partial_coverage`, `no_format_issues`, and the report states its own scope. |
| Guidance helper | `orders_assistant/csv_guidance.py` | Optional RAG over four finding categories (`csv_type`, `csv_date`, `csv_missing`, `csv_structure`). Builds an allowlisted payload (category and line number only), retrieves runbook passages, asks one model call for a next check, and **accepts the answer only if** the cited source was in the prompt, matches the category, is the "Next check" section and the quote equals that passage word for word. Otherwise the answer is suppressed. An optional agent (LangGraph) may choose "evidence" and "search" at most once each. |
| Retrieval | `orders_assistant/investigate.py` | 14 markdown runbooks in `runbooks/`, each in a fixed four-block shape, split into "Symptoms" and "Next check" chunks with stable ids. Chroma persistent collection named by a fingerprint of the corpus and embedding model, so a changed corpus re-embeds. A keyword-search helper also exists (`keyword_search`). |
| Explanations | `orders_assistant/explain.py` | Evidence-based Gemini error explanations with settings read from secrets or environment. |
| Pages | `app.py`, `pages/2_Investigate.py`, `pages/3_Claims_Onboarding.py`, `orders_assistant/investigation_ui.py`, `query_desk.py` | Streamlit, upload required, no sample data preloaded. `query_desk.py` is only the shared masthead and styling. |
| Policy docs | `docs/rag-policy.md`, `docs/csv-review.md` | The rules the code follows: Python decides pass or fail, retrieval never changes a rule, opt-in for any model call, suggestions never change data, no raw cells or headers leave the server. |
| Older pipeline | `orders_assistant/pipeline_v2.py`, `core.py`, `storage.py` | An orders and inventory load pipeline kept as learning exercises. Superseded by the CSV review contract. |

Stack: Streamlit 1.50, LangChain core, `langchain-google-genai`, LangGraph, Chroma, Pydantic.

## Verified here

Checked on 2026-12-02 by cloning the repository into a scratch folder and installing its `requirements.txt` in a
fresh Python 3.12 environment (nothing was changed in the old repository):

- **34 tests pass** (plus 12 subtests) across `test_csv_check.py`, `test_app.py`, `test_v2.py` and
  `test_gemini_settings.py`. The rest of the suite (claims platform and scenarios) was not run for this note.
- **No live model call was made.** The guidance helper's behaviour is read from the code and its tests, not
  from an evaluation run. The repository records no accuracy or grounding measurements for it.
- **No hosted Query Desk demo is recorded.** The Render Blueprint in that repository (`render.yaml`, `Dockerfile`)
  starts the FastAPI claims platform (`claims_platform`), not the Streamlit pages. No Streamlit URL appears in
  the README or docs, so whether the Streamlit pages are hosted anywhere could not be verified from the repository.

## What the Query Desk product can reuse

| Piece | Plan | Notes |
|---|---|---|
| **Citation acceptance rule** (source was in the prompt, category and section match, quote equals the passage) | **Port the idea.** | The strongest piece. For document Q&A it becomes: a cited quote must appear in a retrieved passage, or the answer is withheld. Add figure checks as a later step if the documents hold numbers. |
| **Allowlisted payload to the model** (category and line only; no raw cells or headers) | **Port the idea.** | Fits the shared guardrails and gateway: the model sees only what the policy allows. Redaction is the platform's job here, not a per-product copy. |
| **Bounded agent** (each tool at most once, at most 3 model calls, read-only) | **Reuse as a design note.** | Keep the bound; do not carry over the LangGraph wiring until the retrieval design is settled. |
| **Corpus fingerprint** (collection named by corpus and embedding model, re-embed on change) | **Port the idea.** | pgvector needs the same guarantee: an index must say which corpus and model built it. |
| **Fixed-format runbooks with stable chunk ids** | **Reuse as input.** | A small, controlled corpus is useful for the first golden questions. Add synthetic documents for the real knowledge base. |
| **`rag-policy.md`** | **Reuse as input, do not copy.** | Rewrite as an ADR once the Query Desk phase is planned. |
| **Deterministic CSV validator** | **Open decision.** | It is not part of "cited answers over documents". Either leave it out of Query Desk, or keep it as a small "file check before upload" step. Decide in the Phase 1 plan. |

## What we drop

- **Streamlit.** The product is a FastAPI service on the shared platform, like the other products.
- **Chroma.** The plan is Postgres with pgvector.
- **The orders and inventory pipeline** (`pipeline_v2.py`, `core.py`, `storage.py`) and the claims pages.
  The claims page code is superseded by `products/claims-onboarding`.
- **The "Query Desk" name for a CSV tool.** Query Desk keeps its meaning here: questions over documents.
- **Direct Gemini wiring in `explain.py`.** Every model call goes through the model gateway.

## What the old code does not have

No evaluation set for guidance quality, no measured grounding or refusal rate, no tenants, no authentication, no
audit log and no usage caps. Those come from the shared platform (gateway, auth, observability, guardrails) and the later Query Desk phases.
