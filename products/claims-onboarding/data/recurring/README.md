# Frozen recurring files (Phase 8; ADR 0020)

Eight synthetic files for three clients, built on each client's week-2 schema, with an answer key
(`weekN.recurring.json`) and a SHA-256 manifest. Regenerate or verify with

    uv run python -m claims_onboarding.synthetic.recurring --write
    uv run python -m claims_onboarding.synthetic.recurring --check

| Client | File | Planted | Expected |
|---|---|---|---|
| CVH | week 3 | nothing | auto-accepted |
| CVH | week 4 | rows x3 | exception (row count) |
| HHP | week 3 | one renamed column | exception (renamed column) |
| HHP | week 4 | service_date in another format | exception (format change, blockers) |
| HHP | week 5 | nothing | auto-accepted |
| BWB | week 3 | one added column | exception (new column) |
| BWB | week 4 | nothing | auto-accepted |
| BWB | week 5 | rows x1.8, nothing else | auto-accepted (inside the 2x limit) |

The baseline is the client's *corrected* week 1 and week 2 (planted-error rows removed). Each file is
judged alone against it. All names, numbers and dates are invented.
