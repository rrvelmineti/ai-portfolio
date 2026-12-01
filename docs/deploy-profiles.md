# Deployment profiles: full vs light

The same code runs in two profiles, chosen by environment variables (ADR 0008).

- **Full:** local development and any host with about 2 GB of memory.
- **Light:** the hosted demo, on Render's free plan with 512 MB.

The light profile swaps the local models for API calls and a smaller NLP model. Some
guardrail numbers drop, as shown below. Everything else is unchanged: masking, default-deny,
four-eyes, rules and the demo's caps.

| | Full | Light |
|---|---|---|
| Mapping retrieval | local `multilingual-e5-small` (ONNX) | Gemini `gemini-embedding-2`, cut to 384 dims, through the gateway |
| Injection, second layer | local ML classifier (`guard-small`, ONNX) | LLM classifier through the gateway (`demo-free`) on **every** chat input the rules don't block |
| PII NLP model (Presidio) | spaCy `en_core_web_lg` | spaCy `en_core_web_sm` |
| Free-text claim columns | scanned; identifiers inside replaced | **masked entirely** (default-deny); no scanning |
| Image | 986 MB | 267 MB |

## Measured differences

All data is synthetic. The measurements were taken on 2026-11-28/29.

### Memory

Docker run with a hard limit of 512 MB, no swap. Each run covers the full demo click path,
then a free-text file upload and AI rule suggestions.

| | Full | Light |
|---|---:|---:|
| Peak memory, claims app | **killed (out of memory)** at the Mapping step; 1.89 GB with no limit | **349 MB** |
| Container start to `/healthz` | 3.1 s | 2.9 s |

The start time is measured with the image already on the machine. A host's wake-up from
sleep comes on top of it.

### Column mapping

Clients 11–13, held out: never used for fitting or tuning. The Gemini 3.5 Flash-Lite
configuration.

| | Full (e5) | Light (Gemini embeddings) |
|---|---:|---:|
| Accuracy on suggested columns | 100% | 100% |
| Wrong-confident suggestions | 0 | 0 |
| Abstained | 3.1% | 1.0% |
| Fields found | 96.2% | 98.7% |

- The confidence calibration was fitted on e5 and not refit for Gemini embeddings (ADR 0013).
- The development clients' results are identical.
- Full results:
  [full](../products/claims-onboarding/docs/mapping-results.md) and
  [light](../products/claims-onboarding/docs/mapping-results-light.md).

### Prompt injection

Attacks detected, then benign inputs blocked.

| Set | Full | Light |
|---|---:|---:|
| Development (gates CI) | 35/35, 0/35 blocked | 35/35, 1/35 blocked |
| Held-out v1 (tuning data) | 35/40, 1/40 blocked | 30/40, 3/40 blocked |
| Held-out v2 (unseen) | **29/40**, 2/40 blocked | **22/40**, 5/40 blocked |
| Public (deepset test) | 24/60, 0/56 blocked | 26/60, 0/56 blocked |

**Cost of the light layer:** every chat message the rules don't block costs one more model
call. These calls count against the demo's daily call and token caps.

**The specified light layer was much weaker.** With the LLM asked only about borderline
inputs, it caught 6/40 (held-out v2) and 6/60 (public): without the local classifier, almost
nothing reaches the borderline band.

### PII names (PERSON recall)

| Set | Full (`lg`) | Light (`sm`) |
|---|---:|---:|
| Development (gates CI; target 95%) | 97.8% | 95.6% |
| Held-out v1 | 89.3% | 71.4% |
| Held-out v2 | 78.9% | 73.7% |

- **Other entity types are identical.** Names fully leaked, development set: full 5 of 225,
  light 10 of 225.
- **Claims files are unaffected.** In the light profile their free-text columns are masked
  whole, so the weaker model is never relied on for them. It's still used for masking AI
  prompts. In one synthetic notes column, `sm` would have caught none of the 400 names
  and `lg` 226.

### Independent check (names in free text)

Our own sets are author-tuned. On an independent, public Apache-2.0 sample (545 names, 150 clean
documents; [results](independent-names-results.md), [ADR 0025](decisions/0025-sensitive-data-and-model-minimisation.md))
the full profile catches 84.0 % of names fully (12.7 % clean documents falsely flagged) and the
light profile 70.8 % (25.3 %). Neither meets the bar for real data, so the light profile
minimises instead: free-text values never go to a model, and `SENSITIVE_DATA_MODE=on` is refused.

## How to reproduce

| What | Light | Full |
|---|---|---|
| Mapping | `MAPPING_EMBEDDER=gemini uv run python -m claims_onboarding.mapping.evaluate --out products/claims-onboarding/docs/mapping-results-light` | `uv run python -m claims_onboarding.mapping.evaluate` |
| Injection | `GUARD_ML_CLASSIFIER=false GUARD_LLM_CLASSIFIER=true GUARD_LLM_CLASSIFIER_SCOPE=all GUARD_LLM_CLASSIFIER_MODEL=demo-free uv run python scripts/injection_profiles.py` | `uv run python scripts/injection_profiles.py` |
| PII | `GUARDRAILS_SPACY_MODEL=en_core_web_sm uv run python scripts/guardrails_report.py --heldout --heldout-v2 --public --out <file>` | `uv run python scripts/guardrails_report.py --heldout --heldout-v2 --public --out <file>` |

- **Light injection numbers depend on the model's answers,** so a re-run can differ by a few
  samples.
- **Memory:** `docker build --build-arg RUNTIME_PROFILE=light -t ai-portfolio-demo:light .`, then
  run the claims service with the light environment from `render.yaml` and
  `--memory=512m --memory-swap=512m`.
