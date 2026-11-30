# 8. Hypercare plan

The first weeks after go-live, when most surprises show up. Durations and thresholds are templates
(`[ ]`), to be agreed with the client.

## Scope and length

- **Length:** `[4]` weekly files, or `[2]` weeks after the first accepted recurring file, whichever is later.
- **Cover:** `[business hours / extended]`, response targets below, one named contact each side.

## What we watch

| Signal | Where | Healthy | Act when |
|---|---|---|---|
| Each file arrives on time | Clients, watch-folder status | within `[window]` | later than `[window]`: contact the client |
| Files accepted vs exceptions | **Exceptions**, **Metrics** (auto-accept rate, exceptions by reason) | exceptions only where something truly changed | the same reason on consecutive files: it is the new normal, update the mapping version |
| What the system accepted alone | **Exceptions → Recently auto-accepted**, daily digest | list looks ordinary | any file whose numbers surprise you (the checks can't see a column that keeps its heading but changes meaning) |
| Rule failures | **Metrics** (rule failures, top rules) | falling over the first weeks | a rule failing on most rows: check the mapping and parse settings first |
| Model calls | **Metrics** (AI calls, errors, latency) | few calls after week 1 (unchanged columns carry with no model) | rising failures: runbook 1 or 2 |
| Notifications | dead-letter count | none | any dead letter: runbook 5 |

## Cadence

| When | What | Who |
|---|---|---|
| Daily, first `[5]` business days | look at Exceptions and the digest; clear or accept with a note | Analyst, Manager |
| Weekly | review meeting: exceptions by reason, rule failures, requests from the client | Support lead + Client |
| End of hypercare | exit review against the criteria below | Delivery lead + Client |

## Handling a change request

A client changes their layout: the next file is an exception (schema or format), not a failure. The analyst
approves the changed columns, a manager accepts with a note (and confirms parse settings for a format
change). Accepting creates the next mapping version; versions only ever get added, never edited. If more than
30% of columns changed, it is a re-onboarding: a full review and a new sign-off.

## Auto-accept decision

During hypercare, review every auto-accepted file for `[2]` weeks. Keep auto-accept on only if no accepted file
was later found wrong. Turning it off is a configuration change (`RECURRING_AUTO_ACCEPT_TENANTS`) and takes
effect for the next file.

## Exit criteria

- [ ] `[4]` consecutive weekly files handled without an unplanned manual fix.
- [ ] No open blocker or major defect.
- [ ] Runbook exercised once (a test failure of scenario 3 or 5).
- [ ] Contacts, caps, retention and secret rotation dates confirmed.
- [ ] Hand-over to steady-state support signed.

## Response targets (placeholders)

| Severity | Example | Response | Resolution target |
|---|---|---|---|
| 1 | unmasked personal data; wrong data accepted | `[30 min]` | `[4 h]` |
| 2 | a client's file can't be processed on its due day | `[2 h]` | `[1 business day]` |
| 3 | a notification missing; wording | `[1 business day]` | `[5 business days]` |
