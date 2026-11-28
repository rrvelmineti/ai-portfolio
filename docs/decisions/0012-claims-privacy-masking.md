# 0012. Claims privacy: column classification, format-preserving surrogates, DB delete guard

- Status: Accepted; **masking policy revised to default-deny in ADR 0013** (Phase 5): a
  column without a PII type stays unmasked only if positively identified as safe.
- Date: 2026-11-28

## Context

From Phase 5 on, a model sees parts of each claims file to suggest column mappings. The
files are full of PHI. We need:
- a masked copy of every row, made at intake, before anything can reach a model;
- a privacy report per file that an analyst can check and correct;
- a status rule so a file can't move on without that report.

The rules engine (Phase 6) still needs the real values. It decrypts them locally and never
sends them anywhere.

Phase 3a's grants let the app role delete a file's derived rows (for re-parse). That needs
tightening, in the database itself, before masked data exists.

## Decision

### Classify columns, then mask whole columns

`privacy/classify.py` gives each column a type:
- `PERSON`, `MEMBER_ID`, `CLAIM_NUMBER`, `NPI`, `IDENTIFIER`, `ADDRESS`, `PHONE`, `EMAIL`, `US_SSN`, `CREDIT_CARD`;
- `DATE`, `DATE_OF_BIRTH`, `ZIP_CODE`;
- `FREE_TEXT`, `NONE`.

The order of evidence is:
1. A saved **correction** for this client: confidence 1.0, method `correction`.
2. **Header hints.** These are regexes on the normalised header (accents stripped,
   camelCase split; English and Spanish). Two hints also need the values to agree:
   - date hints need at least half the values to parse as dates;
   - NPI hints check 10-digit, Luhn-valid values (method `header+values`).
3. **Values alone:**
   - Luhn-valid NPIs (≥ 80 %);
   - dates (≥ 80 %);
   - long multi-word text (≥ 50 %) → `FREE_TEXT`.
4. Otherwise `NONE`.

Masking is column-level and fast. Presidio (core guardrails `detect`, Safe Harbor
entities) runs **only on `FREE_TEXT`** columns. What it finds is replaced in the same ways:
surrogates, year-only dates, ZIP3.

### Format-preserving surrogates, not typed placeholders

Typed placeholders such as `<MEMBER_ID_7>` would hand the Phase 5 model the answer and
inflate mapping accuracy, so identifier columns get **surrogates** instead
(`privacy/surrogate.py`). A surrogate is:
- **deterministic per file:** HMAC-SHA256 keyed by
  `HMAC(tenant hash key, "claims-surrogates:" + file id)`. The same input gets the same
  surrogate everywhere in that file, so duplicate and cross-row checks still work on masked
  data. Another file gets different surrogates.
- **the same shape:** same length; letter → letter (case kept); digit → digit; separators
  kept.
- **valid where it matters:** an NPI keeps its first digit and gets a valid check digit
  (Luhn over `80840` + NPI). A card number gets a valid Luhn digit.
- **never** one of these:
  - the original value;
  - any other original value of the file's masked columns;
  - shared by two different originals;
  - text containing a type label (`npi`, `zip`, `person`, `member`…).

  It redraws until all four hold.

The column type lives **only in the privacy report**, never in masked rows or model
context.

### Safe Harbor dates and ZIP codes that keep their shape

- **Person-related dates** keep the year and the shape: `03/14/2024` → `##/##/2024`,
  `2024-03-14` → `2024-##-##`. Only a plausible year (18xx–20xx) is kept, so `0314` →
  `####`.
- **A date of birth** implying age 90 or more becomes `90+`.
- **ZIP codes** keep the first three digits, or `000` for the restricted three-digit areas:
  `12345` → `123##`.

### NPIs and claim IDs are masked

This is a conservative choice. NPIs identify providers, not patients, and are public. But a
rare provider plus a date can narrow down a patient, and Safe Harbor's "any other unique
identifying number" covers them. The synthetic PII key also treats group number, payer
reference and referral code as identifiers. Line count, plan code, adjustment and revenue
code are not PII. Member ZIP is `ZIP_CODE`.

### Privacy report and corrections

`claims.privacy_reports` holds one report per file. For each column the report gives:
- type, confidence and method;
- whether the column was masked, and why or why not.

It also gives masked counts per type, the columns left unmasked with a reason, timing, and
the surrogate key's id. It holds **no values**.

`PATCH /files/{id}/pii-classifications` (analyst and above) corrects column types:
- allowed while the file is `received` or `masked`;
- re-masks the file;
- saves the corrections in `clients.pii_overrides`, so the client's next files use them;
- audited as `claims.privacy.classification_corrected`.

`GET /files/{id}/privacy-report` is analyst and above, and audited.

### Status guard and the model context

- `received → masked` requires a privacy report (the Phase 1 strict-xfail test now passes).
- `build_model_context(file, n=5)` returns the headers plus `n` non-blank masked rows. It
  refuses a file without a report. It is the only path from claims data to a model.

### The delete guard lives in the database

Migration 0003 adds `claims.guard_derived_delete()`, a `BEFORE DELETE … FOR EACH ROW`
trigger on `file_rows` and `file_columns`. A delete by anyone except the table owner is
refused (`insufficient_privilege`) unless both of these hold:
- the transaction set `claims.tenant_id` (via `SET LOCAL`, `set_config(..., true)`) to the
  row's tenant;
- the parent file is at `received`.

So a direct SQL `DELETE` as the app role fails for:
- another tenant's rows;
- rows when no tenant is set;
- any file past `received`.

`reparse` sets the tenant first. The owner bypass keeps migrations and the nightly demo
reset working.

`file_rows` gets a **column-level** grant, `UPDATE (masked)`, for corrections. The app role
still can't change `data`, hashes or flags.

## Measured (in the PR)

Over the 20 synthetic files (`python -m claims_onboarding.privacy.evaluate`):

| Measure | Result |
|---|---|
| PII columns | 158 |
| Precision / recall | 1.0 / 1.0 |
| Exact-type accuracy | 1.0 |
| Masking time | ~55–65 ms per 1,000 rows |

The timing has no free text in the synthetic data, so Presidio never runs.

**These figures are in-sample.** The header hints were written knowing the synthetic
headers. With headers hidden (values only), precision is 1.0 and recall 0.57: values alone
find NPIs and dates, not names or IDs. Real client files will score lower. Corrections,
saved per client, close the gap after the first file. CI asserts recall 1.0 on the
synthetic set as a regression guard, not as a claim about real data.

## Consequences

- Masked rows look like real data, so Phase 5 mapping accuracy is measured on realistic
  input, with no labels leaking the answer.
- Surrogates are not reversible from masked data alone. Re-identifying a value needs the
  original, the tenant's hash key and the file id. Rotating `CLAIMS_HASH_KEYS` changes
  future surrogates; the report records which key was used.
- Short identifier spaces (for example a letter plus three digits) can produce a surrogate
  in one file that equals a real value in another client's file. Within a file this can't
  happen (reserved originals). The no-PII-in-prompts test therefore checks each file
  against its own prompt.
- A wrongly classified `NONE` column is the residual risk. The report lists every unmasked
  column with its reason, so an analyst can catch it, and corrections persist.
- Postgres now holds a trigger function, so Postgres-specific migrations are a hard
  dependency (they already were, for JSONB).
