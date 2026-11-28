# 0015. Claims rules: ported engine, built-in library, four-eyes builder, AI suggestions

- Status: Accepted
- Date: 2026-11-28

## Context

Each mapped file is checked for data quality before go-live. Blocker failures send the
file back to the client (`issues_sent`); otherwise it goes to sign-off. Requirements:
- the checks must reproduce the old engine and the Phase 2 answer keys exactly;
- analysts need to add their own rules without code, with a second person approving;
- a model may suggest rules, but only ever sees masked data;
- re-running must give the same answer.

## Decision

### Engine (`rules/engine.py`)

- **Rule shape:** a rule is structured, `{field, type, params, severity}`. It also keeps
  the old engine's plain-language phrase, in both directions (for example
  `not before service_date` ↔ `{type: not_before, params: {field: service_date}}`).
- **Types:** required, unique, number, not negative, date (the client's format or a fixed
  one), not in the future, not before / not after / not greater than another field,
  ICD-10, one of, exact length (characters or digits), and between (numeric range).
- **Semantics kept exactly from the old engine:**
  - a blank value fails only `required`;
  - a value that fails its own format is never reported again by date-relative or
    cross-field rules;
  - `unique` reports later repeats (case-insensitive).
- **Two independent implementations.** The Phase 2 reference checker
  (`synthetic/rules.py`) stays separate. The engine is a second implementation, so
  agreement between them is a real test.
- **Speed:** rules run a column at a time on decrypted values, in memory only. Dates are
  parsed once per distinct value.

### As-of date: the file's received date

`not in the future` and every date-relative rule compare with the day the file was
received, never the wall clock. Each result stores that `as_of` date. A test re-runs the
rules with the clock moved forward a year and gets identical results.

### Built-in library

The dictionary's 32 rules become active version-1 `built_in` rule definitions for each
tenant, created on first use by `system` and audited. There's no four-eyes step: the PR
that changes the dictionary is their review. Any later change to a built-in rule goes
through the builder, so through approval.

Date rules use the client's `date_format`; number rules use its `amount_style`. Both are
new client fields, which the seed sets from the synthetic profiles and an analyst can
edit.

### Running rules

- The file moves `under_review → rules_run`. A re-run at `rules_run` replaces each rule
  version's result.
- Each field's column comes from the file's **approved** mappings.
- **Missing fields:**
  - a **required field with no mapped column** is one **blocker** result, noted "required
    field not mapped";
  - rules on an unmapped *optional* field are skipped and listed.
- **Examples:** up to five per rule, each a row number plus the **masked** values of the
  fields involved. Original values are never stored.
- **Next status:** the run recommends `issues_sent` if any blocker failed, otherwise
  `ready_for_signoff`. The existing status guard enforces it.

### Builder and four-eyes

- **Form:** field, type, parameters and severity, validated by the engine. A preview shows
  counts and masked examples on a file, without saving anything.
- **Saving** makes a **draft**: a new rule, or the next version of an existing rule key.
- **Approval:** someone **other than the author** approves it, which makes it active and
  retires the previous version. Rejection needs a reason.
- **Reproducibility:** results point at the exact rule version they ran, so old results
  stay reproducible after a rule changes.
- Every step is audited.

### AI-suggested rules (`rules/suggest.py`)

- **One gateway call per file.** The model sees:
  - the dictionary with its existing rules;
  - per mapped field, a profile computed from **masked** values: shape, blank and distinct
    shares, a few masked samples, and min/max for amounts (amounts are never masked).

  Profiles go inside `wrap_untrusted`, and guardrails stay on.
- **Checking proposals:**
  - a proposal must match the engine's schema; invalid ones are dropped;
  - repeats of existing rules are marked as duplicates;
  - each proposal is run locally on the original values, so the analyst sees how many rows
    it would flag.
- **Accepting** a suggestion makes an `ai` draft, which still needs a second person's
  approval.
- **Hidden and flagged** (added after the first results):
  - **exact duplicates** of existing rules (same field, type, parameters and severity) are
    hidden and only counted;
  - a suggestion with the same check but a different severity is shown as a **variant**;
  - a suggestion that would flag **more than 20% of rows** is marked **"suspicious: review
    carefully"** on the screen, in the API and in the results doc. In the evaluation, the
    rules that flagged that much were usually wrong.

**Evaluation.** Every cell a new suggestion flags falls into one of three groups:
- **hit:** the error key has an error in that cell;
- **false positive:** no keyed error, and the rule type is one the dictionary already
  applies to that field, so the reference checker confirms the cell is valid;
- **unverified:** a new kind of check the keys don't cover, such as outlier amounts.

These are reported per client and per model.

## Results

[`products/claims-onboarding/docs/rules-results.md`](../../products/claims-onboarding/docs/rules-results.md):

- **Agreement:** the built-in library finds exactly the keyed errors on **all 26 files**
  (681 errors, 0 missed, 0 extra). Client 1 week 1 gives the original **52** plus the
  **4** derived `paid_date` errors.
- **Performance:** 100k rows with 32 rules in about **0.8–1.1 s**, about 0.1 s per 10k
  rows, with about **50 MB** peak memory. The budget is 10 s.
- **AI suggestions:**
  - Gemini 3.5 Flash-Lite ran on all 26 files.
  - Groq `gpt-oss-120b` ran on 14 files before its free tier's **daily** token limit was
    reached (HTTP 429, 200,000 tokens per day). The rest count as model errors.
  - Most proposals repeat existing rules.
  - Where new rules can be judged, precision is often 100% but recall is low (0–30% of
    keyed cells): the built-in library already covers what the keys plant.
  - The largest *unverified* counts are mostly **wrong rules**:
    - backwards logic: Gemini's `paid_date not after service_date`, which flags almost
      every row;
    - lengths or value lists guessed from masked shapes, such as `member_id exactly 11
      digits`, `claim_status exactly 8 characters`, or a narrow `place_of_service` list.
  - This is why every suggestion shows how many rows it would flag and needs two people
    to adopt it. A rule that flags nearly everything is almost always wrong.

## Consequences

- Two implementations of the same semantics must be kept in step. The agreement test
  fails as soon as they drift.
- A required field with no mapped column blocks go-live. That's deliberate: a file can't
  go live without its claim ID, member, dates or amounts.
- Built-in rules change only through code review plus, after creation, the builder's
  four-eyes step.
- AI suggestions are advisory. Their value lies mostly in the *unverified* group, which
  needs an analyst's judgement. The keys can't score it.
