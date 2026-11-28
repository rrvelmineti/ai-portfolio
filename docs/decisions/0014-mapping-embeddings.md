# 0014. Mapping embeddings: local multilingual-e5-small on ONNX

- Status: Accepted
- Date: 2026-11-28

## Context

Phase 5 retrieval compares each client column with two things:
- the dictionary's field descriptions;
- the tenant's approved mappings.

This needs a sentence embedding that is:
- free (no paid service, no card);
- multilingual: clients 1–10 already include Spanish headers, and held-out client 12 is
  French;
- small enough for a free host next to the guardrails classifier.

We compared local ONNX models with Gemini embeddings before adding anything.

## Options measured

The task: embed each mapped header of clients 1–10 (258 columns, 135 distinct headers)
and pick the nearest of the 13 dictionary fields. This is retrieval alone, with no
heuristics and no LLM. Measured on 4 CPU cores, int8 models.

| Option | Licence | Size | Top-1 | Top-3 | Speed |
|---|---|---|---|---|---|
| all-MiniLM-L6-v2 (English only) | Apache-2.0 | 23 MB | 0.640 | 0.868 | 0.95 ms/header |
| paraphrase-multilingual-MiniLM-L12-v2 | Apache-2.0 | 118 MB | 0.636 | 0.779 | 1.65 ms/header |
| **multilingual-e5-small** | **MIT** | 118 MB | **0.694** | **0.926** | 1.11 ms/header |
| Gemini `gemini-embedding-2` (3072 dims) | API | none | **0.876** | **0.946** | ~22 ms/text over the network; free tier 100 inputs/min |

The Gemini row was measured after the decision, once a key worked: same task, same
texts, through Gemini's OpenAI-compatible endpoint. **It wins clearly on retrieval alone.**

The decision stands for now, as agreed. Gemini would mean:
- a network call per file;
- a free-tier quota of 100 inputs a minute; the benchmark itself hit HTTP 429 until paced;
- masked headers and shapes leaving the machine for one more provider, under free-tier
  terms that allow training on inputs (ADR 0013).

Retrieval is also one signal of three, and with a model in the loop the end-to-end numbers
are already high. **Candidate follow-up:** an embedder switch behind the existing
`Embedder` interface, measured end to end (not just top-1), and on paid/BAA terms before
any real data.

## Decision

- **Model:** `intfloat/multilingual-e5-small`, int8 ONNX.
- **Pinned** to Hub revision `614241f`. Every file is checked against its size and SHA-256
  before use:
  - the model graph;
  - `tokenizer.json`;
  - the model card, which carries the MIT licence.
- **Loading rules:** the same as the guardrails classifier (ADR 0007): data files only, no
  pickles, no remote code, fail closed.
- **Download:** `scripts/download_guard_model.py` now fetches both models; CI caches them
  together.
- **No new Python package:** `onnxruntime`, `tokenizers` and `numpy` were already locked.
  NumPy is now declared on the product at its locked version.
- **Prefixes, as e5 requires:**
  - `query:` for a client column;
  - `passage:` for a dictionary field description;
  - `query:` on both sides when comparing a column with an approved column (the symmetric
    case).
- **Embedded text:** the readable header plus the *shape* of the masked sample values (for
  example `A{2}9{7}` or `9{4}-#{2}-#{2}`), never the values.
- **Storage:** approved examples live in `claims.mapping_examples` as `vector(384)`, with an
  HNSW cosine index, scoped by tenant. Dictionary fields are embedded in memory: 13 short
  texts.

## Consequences

- **Memory and size:**
  - about 150 MB more memory when mapping runs. The model loads lazily on first use.
  - the deploy image grows by about 135 MB.

  On 512 MB free hosts this sits next to the 268 MB injection model. If it doesn't fit,
  Gemini embeddings are the fallback. They're also more accurate alone (above), but cost a
  network call and free-tier limits.
- **Retrieval alone confuses close fields.** For example, `Patient Birth Dt` comes out
  nearest to `paid_date` by 0.002. That's why it is one signal of three, combined with
  calibrated weights (ADR 0013).
- **pgvector:**
  - needs the `vector` extension, which migration 0004 creates. It needs a role allowed to
    do that: a superuser, or a host such as Supabase or Neon.
  - CI already runs `pgvector/pgvector:pg16`.
  - The schema has no `pgvector` Python dependency: a small SQLAlchemy type handles it.
- **Changing the model:** a new embedder means re-embedding approved examples. Each row
  records the embedder that made it.
