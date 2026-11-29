# 0018. Claims onboarding progress in HubSpot: a one-way sync

- Status: Accepted
- Date: 2026-11-30

## Context

Sales and account managers want to see where every client is in onboarding without asking the
implementation team. Their tool is a CRM (HubSpot's free CRM here). The platform already has
the data and, since Phase 7a, a reliable way to tell other systems about it (the outbox).

## Decision

### One way, platform to HubSpot

The platform is the source of truth for onboarding state; HubSpot is a *view*. We only write
to HubSpot. Reading back or accepting edits from HubSpot would make two systems answer "what
stage is this client in?", need conflict rules, and create a path from a CRM user's keystroke
into a process whose steps (mappings, rules, letters, sign-off) are four-eyes controlled. A
person who changes a deal by hand changes it until the next sync or `crm reconcile`, which
puts it back.

### Model

- **Client = company** (name, plus the unique `claims_client_code`).
- **Onboarding = one deal per client**, in the "Implementation" pipeline, named
  "`<code>` onboarding", with the unique `claims_external_id` = `<tenant slug>:<client code>`.
  One deal per client, not per file: a corrected file isn't a new sale. The deal's stage follows
  the client's **latest file**:

  | File status | Stage |
  |---|---|
  | received | Received |
  | masked, mapped, under_review, rules_run | Mapping |
  | issues_sent | Issues sent |
  | ready_for_signoff | Ready for sign-off |
  | live | Live |

- **Before go-live** a corrected file moves the deal back (to Received): that is true, and
  visible. **Once the deal reaches Live it never moves back.** Files that arrive after go-live
  (the recurring feeds of Phase 8) only update `claims_row_count`, `claims_open_blockers`,
  `claims_last_event_at` and the link. The rule is enforced twice: from our database (a client
  that ever went live is at Live) and from HubSpot (the deal's stage is read first; a deal
  already at Live is written without a stage), so a restored backup or a reset demo can't
  demote it.
- The stage labels, the status-to-stage table, the property names and the pipeline's label are
  in `crm/hubspot.yaml` (override with `HUBSPOT_CONFIG`), validated when loaded.

### Fields (the whole list)

| Object | Field | Notes |
|---|---|---|
| company | `name` | the client's name |
| company | `claims_client_code` | unique; the upsert key |
| deal | `dealname`, `pipeline`, `dealstage` | standard |
| deal | `claims_external_id` | unique; the upsert key |
| deal | `claims_row_count` | rows in the latest file |
| deal | `claims_open_blockers` | blocker rules failing on the latest file |
| deal | `claims_last_event_at` | when the latest file last changed status |
| deal | `claims_link` | back to the file in the platform |

Six custom properties of the ten HubSpot Free allows. **No row data, no PII, no rule details,
no column headings**: counts, a stage, a time and a link. A test sends client 1's real file
through the sync and checks that none of its personal-information values or rule texts
appear in any request.

### Sync (reuses the 7a outbox)

- A new outbox destination, `hubspot`. A row means only "sync this client" (client id), and
  **delivery reads the client's current state then**, so a retried, delayed or out-of-order
  delivery can't push an old stage, repeats are harmless, and waiting rows for one client are
  coalesced. Retries, backoff, dead-lettering and the resend on startup are the 7a ones.
  **Coalescing joins only a row delivery hasn't claimed.** Delivery counts the attempt and
  commits *before* it reads the client and calls HubSpot; a change that arrives after that
  queues a new sync. (The first version joined a row while it was being sent, and the live
  check showed a deal left at "Mapping" after two status changes seconds apart; it is now
  covered by a regression test.)
- Upserts by the unique properties (`batch/upsert` with `idProperty`) mean a repeat updates
  one record and never creates a second. The deal is associated with its company
  (the default association, idempotent). Each sync is a handful of batched calls.
- **Rate limits.** HubSpot Free allows 100 requests per 10 seconds per app and 250,000 a day.
  A 429 is waited out using `Retry-After` (capped at 30 s, up to three times); if it persists
  the delivery fails as `rate_limited` and the outbox tries again later.
- **Token.** `HUBSPOT_TOKEN` only (a bearer token from HubSpot's developer platform: legacy
  private apps can no longer be created after 26 October 2026). It is used in one place, the
  `Authorization` header, and never stored, logged or put in an error: failures are short codes.
  Only `https://api.hubapi.com` is called.
- **Default-deny.** Nothing syncs unless **both** `HUBSPOT_TOKEN` and `HUBSPOT_TENANT` are set,
  and only for that tenant. With the tenant unset no rows are queued, and a row that exists
  anyway is marked dead at delivery without a call; `setup` and `reconcile` refuse to run.

### Commands

- `python -m claims_onboarding.crm setup [--prune-default-stages]`: idempotent. Creates the
  properties; finds the pipeline by label, or creates it, or (Free: one deal pipeline) renames
  the default pipeline and adds the stages; with the flag, deletes the default sample stages
  that hold no deals (never a closed stage).
- `python -m claims_onboarding.crm reconcile [--client CODE]`: re-syncs every client's current
  stage, counts and link in batches. This is the repair for drift.

## Consequences

- Sales sees stage, size, blockers and recency per client, with a link, without asking.
- HubSpot Free is one pipeline: on Free the default pipeline *is* "Implementation", so other
  deals in that account share it. A paid account can keep a separate pipeline.
- One HubSpot account serves one tenant for now. **Future work: per-tenant HubSpot
  configuration** (a token and a mapping per tenant, stored sealed like watch-folder
  credentials, instead of one environment-wide token).
- Deletion isn't synced: deleting a client or a deal in the platform doesn't delete it in
  HubSpot.
- **Salesforce is the enterprise equivalent**: the same shape (an Account per client, an
  Opportunity per onboarding with a stage picklist, an external-id field used for upserts, a
  connected app with the OAuth client-credentials flow, daily API-call allowances by edition).
  The snapshot and the outbox destination carry over; only the client in `crm/hubspot.py` and
  the mapping file would be replaced.
