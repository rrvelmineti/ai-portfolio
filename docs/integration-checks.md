# Integration checks

Each outbound integration is verified once against a **test destination**, then the same event is
sent again to prove that a duplicate is delivered once. The checks run on GitHub Actions
(`Integration checks`, run on request) with the repository's own secrets; this container never
holds them. `scripts/integration_checks.py` does the work, using a scratch Postgres for the outbox,
so it never touches the demo's data.

| Integration | Test destination | "The same event again" | Needs |
|---|---|---|---|
| Signed webhooks | our reference receiver, over real HTTP on the runner | the receiver gets the same delivery twice after a lost answer and acts once (it keeps the `X-Claims-Delivery` ids it has seen) | nothing |
| Slack incoming webhook | the configured webhook | delivery is run again for the already-sent event: no second post | secret `SLACK_WEBHOOK_URL` |
| GitHub `workflow_dispatch` | `integration-check-target.yml` in this repository (records the dispatch, opens no issue) | delivery is run again: no second dispatch, and exactly one run of the target for the event | the workflow's own `GITHUB_TOKEN` with `actions: write`; no personal token |
| HubSpot | the project's free HubSpot account (synthetic records only) | a synthetic company and deal are synced twice: the second sync updates the same two records and creates none; the records are then archived | secret `HUBSPOT_TOKEN`, variable `HUBSPOT_TENANT` |

A check whose credentials are absent is reported **SKIPPED** with the reason; it is never faked.

## What makes a duplicate arrive once

- **Never two senders at once.** A worker locks the outbox row (`FOR UPDATE SKIP LOCKED`) and holds a
  five-minute lease on it while it sends; another worker, process or the `retry` command leaves it alone.
  Found by a test that showed two concurrent workers sending the same event twice; fixed (ADR 0027).
- **Sent means sent.** A row marked sent is never picked up again.
- **At least once, acted on once.** If the receiver got an event but its answer was lost, the event is sent
  again with the same `X-Claims-Delivery` id. A receiver that must act once keeps the ids it has seen; the
  reference receiver does, and counts the repeat (`GET /stats`).
- **HubSpot** upserts by unique custom properties, so a repeat updates one record and never creates a second.

## Results

Dated runs, newest first. Each row links the workflow run that produced it.

| Date | Check | Result | Run |
|---|---|---|---|
| 2026-12-01 | Signed webhooks (final run) | PASS: event 1 delivered once; event 2 sent twice after a lost answer, receiver counted 2 received / 1 duplicate ignored | [https://github.com/rrvelmineti/ai-portfolio/actions/runs/46675480454](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46675480454) |
| 2026-12-01 | GitHub workflow_dispatch (final run) | PASS: 1 dispatch, 1 new run of the target ([run](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46675629483)), row sent after 1 attempt | [https://github.com/rrvelmineti/ai-portfolio/actions/runs/46675480454](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46675480454) |
| 2026-12-01 | Slack incoming webhook | SKIPPED: `SLACK_WEBHOOK_URL` not configured | [https://github.com/rrvelmineti/ai-portfolio/actions/runs/46675480454](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46675480454) |
| 2026-12-01 | **All checks, final run** | Signed webhooks PASS; GitHub dispatch PASS (1 dispatch, 1 run: [https://github.com/rrvelmineti/ai-portfolio/actions/runs/46702105126](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46702105126)); Slack SKIPPED (not configured); HubSpot PASS. Workflow green | [https://github.com/rrvelmineti/ai-portfolio/actions/runs/46701952875](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46701952875) |
| 2026-12-01 | HubSpot idempotence (same run) | PASS: the same event synced twice (1 company, 1 deal each time, no errors); read back by id after each sync: 1 company and 1 deal, then 1 and 1, with the same HubSpot ids and zero new records on the repeat. Test records archived afterwards | [https://github.com/rrvelmineti/ai-portfolio/actions/runs/46701952875](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46701952875) |
| 2026-12-01 | HubSpot, earlier attempts | 401 unauthorized with the old token (runs [46675480454](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46675480454), [46694596720](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46694596720)); with a new service key both syncs succeeded but the check counted 0 records because it used HubSpot search, which lags writes (run [46698318219](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46698318219)); fixed to read back by id | see links |
| 2026-12-01 | Earlier runs (script bugs fixed afterwards) | First run counted too many deliveries/runs; second run passed webhooks and GitHub | [https://github.com/rrvelmineti/ai-portfolio/actions/runs/46663947115](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46663947115), [https://github.com/rrvelmineti/ai-portfolio/actions/runs/46670937977](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46670937977) |
| 2026-12-01 | Daily digest | Ran with `DIGEST_ENABLED=true`: 1 tenant, 0 queued (no Slack destination) | [https://github.com/rrvelmineti/ai-portfolio/actions/runs/46663975532](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46663975532) |
| 2026-12-01 | Audit chain verify | PASS (first run, no previous heads); head hash published as artifact | [https://github.com/rrvelmineti/ai-portfolio/actions/runs/46663966498](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46663966498) |

Local, automated evidence (every build): `test_outage_recovery.py` (real HTTP receiver taken down and
brought back; a lost answer; two workers), `test_notify.py`, `test_crm.py`. A recorded local drill of an
outage and recovery is in [recovery-drill.md](recovery-drill.md).

## Running them

Actions → **Integration checks** → Run workflow (from `main`). The result table is in the job summary and
the `integration-checks` artifact. To add Slack, add the repository secret `SLACK_WEBHOOK_URL` (a
`hooks.slack.com/services/...` URL) and run again.
