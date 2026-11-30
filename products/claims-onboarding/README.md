# products/claims-onboarding (Spec 1)

Takes each new health plan client's claims extract from first file to go-live:
- AI column mapping that sees headings only;
- privacy masking before any model call;
- versioned rules checked by code on every row;
- issue letters and resubmissions;
- a four-eyes go-live sign-off.

It rebuilds [`claims-onboarding-platform`](https://github.com/rrvelmineti/claims-onboarding-platform)
on the shared platform (auth, gateway, guardrails, observability). What the old app has,
and what we keep or replace: [`docs/current-state.md`](docs/current-state.md).

**Synthetic data only.** This is not a HIPAA-compliant system.

## Phases

Build order: 1, 2, 3a, **4, 5, 6**, then 3b, 7, 8, 9.

1. **Multi-tenant data model** — **Done**
   - Tables in schema `claims` (Alembic, `tenant_id` on everything, composite
     `(tenant_id, id)` foreign keys): clients, data_dictionaries (versioned), files
     (status lifecycle), file_columns, mappings (suggested / approved / rejected,
     confidence, model, approver), rule_definitions (versioned, built-in vs
     analyst-built), rule_results, issue_letters, go_live_signoffs.
   - File status machine: received → masked → mapped → under_review → rules_run →
     issues_sent | ready_for_signoff → live; send-back under_review → mapped with a
     required reason; invalid transitions raise. ready_for_signoff only with zero
     blocker rule results. A rejected sign-off needs a reason and goes back to
     under_review (internal fix) or issues_sent (client resubmits). A corrected file
     is a new file with `previous_file_id`.
   - Roles: analyst maps and reviews; manager (admin) signs off; viewer read-only;
     four-eyes: whoever approved a file's mappings can't sign off its go-live.
   - Every state change writes to the audit log.
   - FastAPI app mounting auth, observability and guardrails; minimal endpoints to
     create a client, register a file, decide mappings, move status and sign off.
   - ADR 0009; [current state of the old app](docs/current-state.md).
2. **Synthetic data:** 10 client claims files with different headers and formats and
   planted errors, each with an answer key — **Done**
   - Dictionary v1: 12 fields + optional `paid_date`; 10 fictional clients (CSV, pipe,
     tab, .xlsx, latin-1, UTF-8 BOM, title lines + TOTAL footer), week 1 and week 2;
     client 1 = the original 2,000-row / 52-error sample with synthetic `Z` procedure
     codes.
   - Mapping and error keys per file, checked both ways; SHA-256 manifest; seeded into
     the demo tenant as `system:seed`; nightly reset clears and reseeds. ADR 0010;
     [data README](data/synthetic/README.md).
3. **Ingestion:** upload, SFTP drop and S3-compatible watch folder; duplicate and format
   checks
   - 3a. Upload: encrypted object storage, intake safety checks, format detection with
     per-client overrides, encrypted parsed rows, intake report (ADR 0011) — **Done**
   - 3b. SFTP drop and S3-compatible watch folders on the same `FileSource` interface
     — Not started
4. **Privacy:** Presidio masking before any model call, `hipaa_safe_harbor` profile,
   privacy report per file — **Done**
   - Column classification with per-client corrections; format-preserving surrogates
     (no type labels in model context); year-only dates that keep their shape; a
     DB-enforced delete guard; `received -> masked` only with a privacy report (ADR 0012)
5. **RAG mapping:** data dictionaries + approved mappings in pgvector; compare Gemini vs
   Groq (free tiers only) on accuracy, cost and speed — **Done**
   - Held-out clients 11-13 frozen first; heuristics (ported) + e5 retrieval (pgvector)
     + one model call per file, combined with calibrated confidence; abstains when unsure;
     approvals feed retrieval (ADRs 0013, 0014; [results](docs/mapping-results.md))
6. **Rules:** built-in claims rule library (ported from the old engine and its 52-error
   answer key) + no-code rule builder with AI-suggested rules — **Done**
   - Engine agrees with all 26 answer keys; as-of = received date; four-eyes builder;
     AI suggestions scored as hits / false positives / unverified (ADR 0015)
7. **Integrations:** issue letters, Slack webhook, HubSpot free CRM sync, an automation
   flow, and a chat assistant ("what's blocking client X?") on our own gateway. The
   automation flow is GitHub Actions (7a, [ADR 0017](../../docs/decisions/0017-claims-letters-and-notifications.md));
   n8n and Power Automate are documented there as alternatives. — **Done** (7a letters,
   notifications and the Actions follow-up, 7b HubSpot sync, 7c the assistant)
   - 7c. The "What's blocking client X?" assistant on the Clients screen
     ([ADR 0019](../../docs/decisions/0019-claims-assistant.md),
     [results](docs/assistant-results.md)): read-only; code reads the data, the model only
     routes a question to one of five intents and words a checked answer.
8. **Recurring feeds:** reapply approved mappings and rules to the next file, flag only
   changes — **Done** ([ADR 0020](../../docs/decisions/0020-claims-recurring-feeds.md),
   [results](docs/recurring-results.md)): unchanged columns carry their mapping with no model
   call; schema and data drift become exceptions with reasons; a clean file is accepted by the
   system where the tenant allows it (`RECURRING_AUTO_ACCEPT_TENANTS`, off by default); a manager
   accepts the rest. Screen: Exceptions.
9. **Showcase:** metrics dashboard, implementation kit, case study, demo script — **Done** ([ADR 0021](../../docs/decisions/0021-showcase-and-guest-manager.md)); the video is recorded from `docs/demo-script.md`

## Phase 1: what exists now

- **Data model:** schema `claims`, migration `0001`; design in
  [ADR 0009](../../docs/decisions/0009-claims-data-model.md).
- **Service** (`claims_onboarding.service`): tenant-scoped, guarded, audited operations.
- **API** (`claims_onboarding.app:create_app`):

| Method and path | Who | What |
|---|---|---|
| `POST /clients`, `GET /clients`, `GET /clients/{id}` | analyst writes, viewer reads | Clients (health plans) in your tenant |
| `POST /clients/{id}/files` | analyst | Upload a file (multipart): safety checks, detection, encrypted storage and rows; 201 + intake report, or 422 with the reasons. Optional `previous_file_id` |
| `GET /intakes/{id}`, `GET /files/{id}/intake` | analyst | The intake report |
| `PATCH /files/{id}/parse-overrides` | analyst | Re-parse a `received` file with overrides, saved for the client |
| `GET /files/{id}/privacy-report` | analyst | Column types, confidence, method and masked counts; never values (ADR 0012) |
| `PATCH /files/{id}/pii-classifications` | analyst | Correct column types `{"columns": {header: type}}`: re-masks the file; saved for the client |
| `POST /files/{id}/suggestions` | analyst | Suggest a target per column of a `masked` file (`{"signals": [...], "alias": "groq-oss"}`); the file moves to `mapped` (ADR 0013) |
| `GET /files/{id}/suggestions` | viewer | Each column's outcome (suggest / abstain / ambiguous / withheld), confidence, candidates, reason and current mapping |
| `POST /files/{id}/mapping-decisions` | analyst | Approve, reject or edit (`{"decisions": [{"file_column_id", "action", "target"}]}`); bulk approve allowed; approvals teach retrieval |
| `POST /files/{id}/rules/run` | analyst | Run every active rule (file moves to `rules_run`); returns the recommended next status (ADR 0015) |
| `GET /files/{id}/rule-results` | viewer | Results by rule and by column; examples are masked |
| `GET /rules`, `POST /rules` | viewer / analyst | List rules; draft a new rule or the next version of one |
| `POST /files/{id}/rules/preview` | analyst | What a rule would flag on a file (counts and masked examples); saves nothing |
| `POST /rules/{id}/decision` | analyst | Approve or reject a draft (not by its author: four-eyes) |
| `POST /files/{id}/rule-suggestions` | analyst | Model-proposed rules with how many rows each would flag |
| `PATCH /clients/{id}/formats` | analyst | The client's date format and amount style |
| `GET /files/{id}` | viewer | File with its columns and mappings |
| `POST /files/{id}/mappings` | analyst | Record a mapping suggestion |
| `POST /mappings/{id}/decision` | analyst | Approve or reject a mapping |
| `POST /files/{id}/transitions` | analyst | Move status `{"to": ..., "reason": ...}` |
| `POST /files/{id}/signoff` | manager (admin) | Go-live decision; four-eyes enforced. Rejecting needs `reason` and `return_to`: `under_review` or `issues_sent` |

Plus `/ui/intake` (a minimal upload screen), `/ui/mapping` (suggestions with confidence and
reason; approve, edit or reject), `/ui/rules` (run rules, results, builder, approvals), and `/auth/*`, `/approvals`, `/metrics`,
`/healthz` and `/readyz` from the platform. Uploads need `CLAIMS_FILE_KEYS`,
`CLAIMS_HASH_KEYS` and `CLAIMS_STORAGE` (see `.env.example` and ADR 0011).

Every accepted file is masked at intake (ADR 0012). A file moves `received -> masked` only
once it has a privacy report. Measure classification and masking speed on the synthetic
files with:

```bash
uv run python -m claims_onboarding.privacy.evaluate
```

Run it locally:

```bash
set -a; source .env; set +a
export RUN_MIGRATIONS_ON_START=true     # local only
uv run uvicorn --factory claims_onboarding.app:create_app --port 8001 --log-level warning
```

Then open http://127.0.0.1:8001/docs.
