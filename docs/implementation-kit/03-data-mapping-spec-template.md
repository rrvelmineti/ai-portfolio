# 3. Data mapping spec (one per client)

Copy this file per client as `mapping-spec-[CLIENT-CODE].md`. It is the human-readable record of
what the analyst approves on the **Mapping** screen; the approved mappings in the product are
the source of truth, and this document is how the client signs them off.

**Client:** `[code]` `[name]` · **Spec version:** `[1]` · **Product mapping version:** `[v1 after go-live]`
**Date format:** `[ ]` · **Amount style:** `[ ]` (set on the client's profile)

## Source file

| Item | Value |
|---|---|
| Format, delimiter, encoding | `[ ]` |
| Header row / title lines / footer | `[ ]` |
| Delivery and schedule | `[ ]` |
| Sample files reviewed | `[file names and dates, no real data in this document]` |

## Target dictionary (claims v1)

Targets, their formats and the rule each carries, from `data/dictionary/claims_v1.json`:

| Target field | Type / format | Required | Rules (severity) |
|---|---|---|---|
| `claim_id` | string, client identifier | yes | required, unique (blocker) |
| `member_id` | string, client identifier | yes | required (blocker) |
| `member_dob` | date YYYY-MM-DD | yes | required, valid date, not in the future (blocker) |
| `provider_npi` | 10 digits | yes | required, exactly 10 digits (blocker) |
| `service_date` | date YYYY-MM-DD | yes | required, valid date, not in the future, not before `member_dob` (blocker) |
| `paid_date` | date YYYY-MM-DD | no | valid date, not in the future, not before `service_date` (blocker) |
| `diagnosis_code` | ICD-10-CM, e.g. E11.9 | yes | required, ICD-10 format (blocker) |
| `procedure_code` | 5 characters | yes | required, exactly 5 characters (blocker) |
| `place_of_service` | 2 digits | no | exactly 2 digits (warning) |
| `billed_amount` | decimal | yes | required, number, not negative (blocker) |
| `allowed_amount` | decimal | no | number, not negative (blocker); not greater than billed (warning) |
| `paid_amount` | decimal | yes | required, number, not negative, not greater than billed (blocker) |
| `claim_status` | paid / denied / pending / adjusted | yes | required, one of the four (blocker) |

## Column mapping (fill in)

| # | Source heading | Example **format** (no real values) | Target field or `unmapped` | Transform needed | Masked? (PII type) | Decided by / date | Notes |
|---|---|---|---|---|---|---|---|
| 1 | `[ ]` | `[ ]` | `[ ]` | `[none / date format / amount style]` | `[ ]` | `[analyst, date]` | `[ ]` |

Rules for filling it in:

- Every source column gets a row, including ones that map to nothing (`unmapped`) and ones that are
  personal data (name, address, phone), so the privacy report can be checked against this list.
- A column that **keeps its heading and format but changes meaning** (billed becomes paid) is not caught by
  the schema checks. Record any such risk in Notes and in the [runbook](07-runbook.md) watch list.
- Day-first versus month-first dates can't be told apart from the data when separators match.
  State the format here and set it on the client's profile.

## Client-specific rules

| Rule | Field | Severity | Source (client, standard, analyst) | Approved by (not the author) |
|---|---|---|---|---|
| `[ ]` | `[ ]` | blocker / warning | `[ ]` | `[ ]` |

## Sign-off of this spec

| Role | Name | Date |
|---|---|---|
| Client data owner | `[ ]` | `[ ]` |
| Our analyst | `[ ]` | `[ ]` |
| Our manager (not the analyst above) | `[ ]` | `[ ]` |
