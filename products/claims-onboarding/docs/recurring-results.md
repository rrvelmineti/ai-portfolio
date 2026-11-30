# Recurring feeds: results (Phase 8)

Synthetic data only; no model is called. Design and its limits: [ADR 0020](../../../docs/decisions/0020-claims-recurring-feeds.md). The frozen files and their answer keys are in `data/recurring/`; regenerate this page with `uv run python -m claims_onboarding.recurring.evaluate --write`.

## What was run

- **Week 2 of all ten clients, as supplied** (each has one renamed and one new column and planted row errors). The first recurring file of each client, against a baseline of one file, so none can be auto-accepted: this measures **detection**, not the auto-accept rate.
- **Eight frozen files** for three clients (CVH, HHP, BWB) on the week-2 schema, each judged alone against a baseline of two accepted files (the client's corrected week 1 and corrected week 2, the latter reviewed by an analyst and accepted by a manager). Three are clean, one is near the row limit (x1.8, nothing else), four have one planted change each.

## Results

| Measure | Result | Target |
|---|---|---|
| Planted changes detected | **100% (24/24)** (week 2: 20/20; frozen: 4/4) | 100% |
| Planted files auto-accepted (false auto-accepts) | **0** of 14 | 0 |
| Clean files auto-accepted | **100% (3/3)** | all |
| Columns needing re-review on clean files | **0%** (max over 3 files) | under 10% |
| Near-limit file (rows x1.8, nothing else) | auto-accepted | auto-accepted |
| Frozen files with the expected outcome and reasons | 100% (8/8) | all |
| Week-2 files auto-accepted | 0/10 | 0 (each has changes, errors and a one-file baseline) |
| Columns needing re-review on a week-2 file | mean 12% (a rename and a new column) | n/a |
| Time in the checks per file | frozen files mean 227.0 ms (clean files 249.2 ms: diff, carry, rules, profile, drift, decision); all 18 files mean 380.5 ms, p95 3600.8 ms (the largest clients' week 2 take longest) | n/a |
| Columns a model would be sent | 22 of 295 columns seen; clean files calling a model: 0 | 0 on clean files |

Human work per file: an auto-accepted file needs **no** decision. A file with changes needs a review of its changed columns (typically one or two), then a manager's accept.

## Frozen files

| Scenario | Planted | Expected | Got | Reasons | Changed/columns | Sent to a model |
|---|---|---|---|---|---|---|
| cvh-w3-clean | - | auto_accepted | auto_accepted | - | 0/17 | - |
| cvh-w4-spike | row_spike | exception | exception | drift_rows | 0/17 | - |
| hhp-w3-rename | renamed | exception | exception | schema_renamed | 1/16 | Rendering NPI |
| hhp-w4-date | format_changed | exception | exception | blockers, format_changed | 1/16 | - |
| hhp-w5-clean | - | auto_accepted | auto_accepted | - | 0/16 | - |
| bwb-w3-added | added | exception | exception | schema_added | 1/17 | Network Tier |
| bwb-w4-clean | - | auto_accepted | auto_accepted | - | 0/16 | - |
| bwb-w5-near-limit | - | auto_accepted | auto_accepted | - | 0/16 | - |

## Week 2, as supplied

| Client | Outcome | Rename found | New column found | Changed/columns | Sent to a model |
|---|---|---|---|---|---|
| NWH | exception | yes | yes | 2/17 | Service Code, Adj Reason |
| CVH | exception | yes | yes | 2/17 | DIAG_CD, ADJ_RSN_CD |
| LSM | exception | yes | yes | 2/17 | totalCharge, payerReference |
| SRH | exception | yes | yes | 2/17 | Procedure Code, Network |
| HHP | exception | yes | yes | 2/16 | Dx1, SubmitChannel |
| SNS | exception | yes | yes | 2/16 | Importe_Pagado, Observación |
| BWB | exception | yes | yes | 2/16 | Charge_Total, Line_Seq |
| PCH | exception | yes | yes | 2/16 | Payment Date, Claim Frequency Code |
| GPH | exception | yes | yes | 2/16 | PROC1, REV_CD |
| RHP | exception | yes | yes | 2/16 | Date of Visit, Referral Flag |

## Limits

- **Synthetic, and written by the same hand as the detector.** The changes were planted by the person who wrote the checks, so 100% detection shows the checks do what they were designed to do, not that they find changes nobody thought of.
- **Small.** Three clean files and one near-limit file: the clean rate has a wide uncertainty (3 of 3 is compatible with a true rate well below 100%).
- **Shapes can't see everything.** A day/month swap inside the same separators, and a column that keeps its heading and its shape but changes *meaning*, are not schema changes; only the data-drift checks can notice the second, and only if the counts move.
- **Week-2 files can't be auto-accepted by design** (changes, planted errors and a one-file baseline), so there is no auto-accept rate for week 2.

