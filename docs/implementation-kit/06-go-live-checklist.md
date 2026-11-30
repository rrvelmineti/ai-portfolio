# 6. Go-live checklist

Go / no-go meeting `[date]`. Each line needs an owner, evidence and a yes. A single "no" on a
**(must)** line is a no-go.

## Data and mapping

- [ ] **(must)** Mapping spec signed by the client's data owner, our analyst and a different manager.
- [ ] **(must)** Latest file has **zero blocker failures**; warnings reviewed and accepted in writing.
- [ ] Client profile set: date format, amount style, parse overrides. Confirmed against two files.
- [ ] Client-specific rules approved by someone other than their author.

## Security and privacy

- [ ] **(must)** Only the data classes agreed in discovery are in the files; no real PHI unless the production workstreams (BAA, key management, retention) are done.
- [ ] **(must)** Privacy report checked: every personal-data column in the spec is masked.
- [ ] **(must)** Secrets are in environment variables or the secret store only; none in code, tickets or chat. `.env` is not committed.
- [ ] File keys and hash keys generated, backed up in the secret store, rotation owner named.
- [ ] Delivery credentials (SFTP / S3) created for this client only, with a rotation date.
- [ ] Usage caps set on model calls `[daily / monthly]`; model provider terms agreed.
- [ ] Audit log retention agreed `[N days]` and who may read it.

## Roles and four-eyes

- [ ] **(must)** At least two people hold the manager role and neither is the analyst who maps.
- [ ] Admin accounts limited to `[n]` named people; no shared accounts.
- [ ] Guest or demo users removed from the production tenant.

## Operations

- [ ] **(must)** [Runbook](07-runbook.md) read by on-call; contacts filled in.
- [ ] Watch folder, if used: a test file was picked up, moved and recorded; failure alert tested.
- [ ] Slack / webhook / HubSpot: a test event arrived; failure path tested (dead letter and resend).
- [ ] Nightly or scheduled jobs set: watch-folder poll `[interval]`, daily digest (`recurring digest`), notification retry.
- [ ] Backups and restore tested for the database `[date]`.
- [ ] Monitoring: health (`/readyz`), error rate, model-call failures, dead-lettered notifications.

## Recurring files

- [ ] **(must)** Decision on auto-accept recorded: **off** (default) or **on** for this tenant (`RECURRING_AUTO_ACCEPT_TENANTS`), with the person who made it.
- [ ] If on: baseline of at least two accepted files exists; the *Recently auto-accepted* list and the daily digest have named readers.
- [ ] Mapping version history understood: v1 at sign-off; a new version only when a manager accepts a changed file.

## Communication

- [ ] Client told the go-live date, the weekly delivery time and what an issue letter looks like.
- [ ] [Hypercare plan](08-hypercare-plan.md) agreed, with the exit criteria.
- [ ] Rollback: how to stop accepting files (disable the source, pause uploads) and who decides.

## Decision

| Role | Name | Go / no-go | Date |
|---|---|---|---|
| Client data owner | `[ ]` | `[ ]` | `[ ]` |
| Our manager (signs off in the product) | `[ ]` | `[ ]` | `[ ]` |
| Platform engineer | `[ ]` | `[ ]` | `[ ]` |
