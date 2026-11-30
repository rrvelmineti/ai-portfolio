# 2. Solution design

Fill in the `[bracketed]` items per client. The shape is fixed by the product.

## Context

`[Client]` sends a claims extract `[weekly]`. We receive it, mask personal data, map its columns to the
claims dictionary, check every row with versioned rules, tell the client what to fix, and have a
second person sign off. After go-live each later file reuses the approved mapping.

## Architecture

```mermaid
flowchart LR
  subgraph client["Client"]
    src["Claims system<br/>weekly extract"]
  end
  src -->|"upload / SFTP / S3 folder"| intake
  subgraph app["Claims onboarding app"]
    intake["Intake<br/>size, type, safety checks,<br/>parse, encrypt"] --> mask["Privacy masking<br/>default-deny"]
    mask --> map["Mapping<br/>analyst approves"]
    map --> rules["Rules<br/>blocker / warning"]
    rules -->|blockers fail| letter["Issue letter<br/>manager approves"]
    rules -->|clean| signoff["Sign-off<br/>manager, four-eyes"]
    signoff --> live(["Live: mapping v1"])
    live --> recur["Recurring checks<br/>schema diff, drift"]
    recur -->|clean, allowed| auto(["Accepted by the system"])
    recur -->|changed| exc["Exceptions<br/>analyst then manager"]
  end
  letter --> src
  app --> gw["Model gateway<br/>masking, caps, call log"]
  gw --> llm["Model provider<br/>[free tier / paid no-training]"]
  app --> notif["Slack, webhook subscribers,<br/>HubSpot stage"]
  app --> db[("Postgres + pgvector<br/>encrypted rows, audit log")]
  app --> store[("Raw file store<br/>[local / S3-compatible]")]
```

## Data flow and what each step sees

| Step | What happens | What a model sees |
|---|---|---|
| Intake | extension, size, content checks; parse using the client's format settings; raw file and rows encrypted | nothing |
| Masking | each column classified; PII masked with format-preserving surrogates; a privacy report records counts, never values | nothing |
| Mapping | heuristics, retrieval from earlier approvals and one model call per file | **headings and masked samples only** |
| Rules | code runs the rules on every row | nothing |
| Letter | wording drafted from the rule results; a manager approves before it is sent | masked failure counts and examples |
| Recurring | schema and drift checks in code; a model is asked only about columns that changed | changed headings and masked samples |
| Assistant | code builds a fact sheet; the model routes the question and words a checked answer | the fact sheet, no row data |

## Roles

`viewer` reads. `analyst` uploads, maps, runs rules and drafts letters. `manager` signs off go-live,
approves letters and accepts exceptions. `admin` manages users, watch-folder sources and webhook
subscribers. Four-eyes: the person who approved a file's mappings can't sign it off or accept its
exceptions, and a letter's author can't approve it.

## Controls

- Audit log row for every state change, with who and when; 7-day retention in the demo, `[N days]` here.
- Secrets only in environment variables; file keys (`CLAIMS_FILE_KEYS`) and hash keys (`CLAIMS_HASH_KEYS`) rotate by adding a key.
- Guardrails fail closed: if a configured safety classifier is unavailable, the model call is refused.
- Usage caps on every model call `[daily / monthly]`; the hosted demo uses 15 per guest and 60 per day.
- Tenant isolation by composite foreign keys; a restricted database role for the app.

## Configuration to decide

| Setting | Options | Our choice |
|---|---|---|
| Delivery | upload / SFTP / S3 | `[ ]` |
| Raw file store | local disk / S3-compatible; `CLAIMS_RAW_RETENTION_DAYS` | `[ ]` |
| Model provider and tier | free / paid, no-training | `[ ]` |
| Auto-accept clean recurring files | off (default) / on for this tenant | `[ ]` |
| Notifications | Slack, webhook subscribers, HubSpot | `[ ]` |
| Free-text columns | `CLAIMS_FREE_TEXT=mask` or `scan` | `[ ]` |

## Out of scope for this design

Real PHI handling, BAA, SSO, X12 837 input, high availability and disaster recovery. Each needs its
own design before a production client.
