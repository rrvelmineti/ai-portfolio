# Case study: Claims onboarding, from a client's first file to go-live

**The problem.** A health plan's claims data arrives as whatever the client's system exports:
different headings, formats and encodings. Getting a new client's extract mapped, cleaned and
signed off is slow, repetitive work. The assumption this project starts from is that it takes
two to six weeks per client; that figure is the brief's, not something measured here, and no
number below depends on it.

**Users.** An *analyst* maps columns and runs checks. A *manager* signs off go-live and accepts
exceptions. A *viewer* (a recruiter, an auditor) reads everything. Clients get a letter listing
what to fix.

**Approach.** The platform does the routine part and shows a person only what needs judgement.
A file is masked before any model sees it, columns get suggested targets that an analyst
approves, versioned rules check every row, a letter lists the failures, and a different person
signs off. After go-live, each weekly file reuses the approved mapping and only *changes* reach
a person.

**Architecture.** One FastAPI app on a shared platform (auth and audit, a model gateway,
guardrails, observability) with Postgres and pgvector. Models are reached only through the
gateway, which applies PII masking and records every call (counts and tokens, never text). The
diagram is in the [README](../README.md#architecture); the walk-through is
[architecture.md](architecture.md).

**Key decisions** (each has an ADR in [`decisions/`](decisions/)):

- **Facts first, not an agent** ([0019](decisions/0019-claims-assistant.md)). The "what's
  blocking client X?" assistant never decides what data is read. Code builds the facts; the
  model only picks one of five intents and words an answer, and a verifier drops any line whose
  citations or numbers don't match the facts.
- **Default-deny masking** ([0012](decisions/0012-claims-privacy-masking.md)). A column is masked
  unless it is positively known to be safe, and the model sees headings and masked samples only.
- **Held-out evaluation** ([0006](decisions/0006-held-out-evaluation.md),
  [0013](decisions/0013-claims-ai-mapping.md)). Test clients were frozen before any model saw
  them, and results are reported as they came out, including the misses.
- **Four-eyes** ([0009](decisions/0009-claims-data-model.md),
  [0021](decisions/0021-showcase-and-guest-manager.md)). Whoever approves a mapping can't sign
  off the file; whoever writes a letter can't approve it; auto-accepting a clean recurring file is
  off by default and every case is listed afterwards ([0020](decisions/0020-claims-recurring-feeds.md)).

**Results.** Every row comes from a committed results document, linked in its last column; the
[metrics screen](https://claims-onboarding-demo.onrender.com/ui/metrics) shows them beside live
counts. A test fails if this table differs from those documents.

<!-- results:begin -->
| Measure | Result | Basis | Source |
|---|---:|---|---|
| Mapping accuracy on suggestions (held-out) | **100%** | 97 held-out columns; 3.1% left for a person | [mapping-results.md](../products/claims-onboarding/docs/mapping-results.md) |
| Wrong and confident (held-out) | **0** | of 97 held-out columns | [mapping-results.md](../products/claims-onboarding/docs/mapping-results.md) |
| Mapping accuracy, hosted demo profile (held-out) | **100%** | 97 held-out columns; 1% left for a person | [mapping-results-light.md](../products/claims-onboarding/docs/mapping-results-light.md) |
| PII columns left unmasked (column level) | **0 of 208** | 158 development + 50 held-out columns, default-deny masking; a column-level measure, not about names inside free text | [mapping-results.md](../products/claims-onboarding/docs/mapping-results.md) |
| PII recall, development set | **99.5% (961/966)** | all entity types combined; the set the detectors were tuned on | [guardrails-results.md](../docs/guardrails-results.md) |
| PII recall, held-out set | **76.9% (50/65)** | all entity types combined; unseen text, much smaller | [guardrails-results.md](../docs/guardrails-results.md) |
| Free-text names caught, light profile (our own held-out set) | **73.7% (held-out v2)** | PERSON recall on unseen text with the 512 MB model; 95.6% on the development set; the full profile reaches 78.9% | [deploy-profiles.md](../docs/deploy-profiles.md) |
| Free-text names fully masked, light profile (independent set) | **70.8% (386/545)** | a public Apache-2.0 synthetic set not written by this project; a partly masked name is a miss; 25.3% of 150 clean documents falsely flagged | [independent-names-results.md](../docs/independent-names-results.md) |
| Free-text names fully masked, full profile (independent set) | **84% (458/545)** | a public Apache-2.0 synthetic set not written by this project; a partly masked name is a miss; 12.7% of 150 clean documents falsely flagged | [independent-names-results.md](../docs/independent-names-results.md) |
| Planted data errors found by the rules | **681 of 681** | across 26 files; 0 files disagree | [rules-results.md](../products/claims-onboarding/docs/rules-results.md) |
| Assistant routing, held-out (Gemini) | **90%** | 9 of 10 questions routed correctly | [assistant-results.md](../products/claims-onboarding/docs/assistant-results.md) |
| Assistant routing, held-out (Groq) | **88.9%** | 8 of 9 questions routed correctly | [assistant-results.md](../products/claims-onboarding/docs/assistant-results.md) |
| Unsupported or invented lines shown (held-out) | **0** | of 38 model-worded lines; unsupported-number rate 0% | [assistant-results.md](../products/claims-onboarding/docs/assistant-results.md) |
| Planted changes detected in recurring files | **24 of 24** | 20 in the week-2 files, 4 in the frozen files | [recurring-results.md](../products/claims-onboarding/docs/recurring-results.md) |
| Files with a planted change that were auto-accepted | **0** | of 14 files with planted changes | [recurring-results.md](../products/claims-onboarding/docs/recurring-results.md) |
| Clean recurring files auto-accepted | **3 of 3** | plus the near-limit file (rows x1.8): 1 of 1 | [recurring-results.md](../products/claims-onboarding/docs/recurring-results.md) |
| Estimated AI cost per file at paid rates | **$0.0021** | mapping suggestions only, 1830 input and 602 output tokens at Gemini 3.5 Flash-Lite list price (as of 2026-11-30); an estimate, the demo pays nothing | [prices.json](../products/claims-onboarding/docs/prices.json) |
| Estimated AI cost per 1,000 rows at paid rates | **$0.0038** | the same estimate spread over 536 rows, the mean of the frozen recurring files; an estimate | [prices.json](../products/claims-onboarding/docs/prices.json) |
<!-- results:end -->

Estimated costs are tokens from those evaluations at paid list prices (see
[`prices.json`](../products/claims-onboarding/docs/prices.json)); the demo itself runs on free
tiers and pays nothing. The mapping figures above are for the full profile; the hosted demo
reports its own, almost identical, row.

**Honest limits.**

- **Synthetic data only.** Nothing here has met real claims, real PHI or a real client's mess.
- **Free tiers.** Rate limits and cold starts shape the demo, and a model can be unavailable;
  the app degrades (rules and heuristics still answer) but the AI parts are then absent.
- **Same author for data and detectors.** The planted errors, the held-out clients and the
  detectors were all written by one person. The held-out sets are small (97 columns, 10
  questions, 3 clean recurring files), so a perfect score means "works as designed", not
  "works on anything".
- **The unseen PII set is the weak spot.** Recall drops from the development set to the unseen
  one (see the two PII rows); that is why masking is default-deny and not detector-first.

**What production would add.** A business associate agreement and paid, no-training model tiers
with a data-processing agreement; handling of real PHI (retention, key management, access
reviews, breach process); real EDI input (X12 837) rather than flat extracts; SSO; an
independently built test set; and load and failure testing at a real client's volume.
