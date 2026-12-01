# Backup and restore

The demo's database is Neon (free plan). This page records what a restore can and cannot do there,
from a rehearsal, and what that means for production.

## What the rehearsal does

The `Neon restore check` workflow (run on request; secret `NEON_API_KEY`, variable `NEON_PROJECT_ID`):

1. reads the project and how much history Neon keeps (`history_retention_seconds`);
2. creates a branch from the default branch **at a past timestamp** (a point-in-time restore);
3. compares its row counts with the live database and verifies the audit hash chain on the copy;
4. deletes the branch.

The restored branch is a copy for inspection; it is never promoted over the live one.

## Result

**2026-12-01 ([run](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46670942813)): a point-in-time restore works on
the free plan.**

| Step | Found |
|---|---|
| History kept | **21,600 s (6 hours)**: a restore can reach back that far at most |
| Restore | a branch was created from `production` as it was 30 minutes earlier; it was ready in seconds |
| Restored data | row counts at that time: 1 tenant, 7 users, 12,317 audit rows |
| Compared with now | identical (nothing had been written in between); a restore is a past state, so a changed database would show only additions since |
| Audit chain on the copy | **verified**: 2 chains, 12,317 rows intact |
| Clean up | the restore branch was deleted |

An earlier run (the first, [run](https://github.com/rrvelmineti/ai-portfolio/actions/runs/46663970773)) created the branch but my script
did not fetch the branch's connection string; that was a bug in the script, fixed since.

**What the free plan cannot do:** keep history longer than six hours, so a problem found after that
cannot be undone by a point-in-time restore. That is a **production gap**: production needs a longer
retention window or exported backups on a schedule (and a restore rehearsal against them).

## What this means for production

- A restore to a point in time is only possible inside the history window (six hours on the free plan,
  measured above). Anything older needs a longer retention or an exported backup, so **long-term backups
  are a production gap.**
- The audit log's hash chain makes a restored copy checkable: `auth.verify_audit_chain()` on the copy shows
  whether the restored history is intact, and a head published earlier (nightly artifact) shows whether it
  is the history that was published.
- Restoring is an operation with a runbook (`docs/implementation-kit/07-runbook.md`, section 9).
