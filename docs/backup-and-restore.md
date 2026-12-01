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

(To be filled in from the first run: the history window the free plan gave, whether the branch was
created, the comparison, and the chain check, with the run link and date.)

## What this means for production

- A restore to a point in time is only possible inside the history window. Anything older needs a
  longer retention or an exported backup; on the free plan the window is short, so **long-term backups
  are a production gap** unless the result above shows otherwise.
- The audit log's hash chain makes a restored copy checkable: `auth.verify_audit_chain()` on the copy shows
  whether the restored history is intact, and a head published earlier (nightly artifact) shows whether it
  is the history that was published.
- Restoring is an operation with a runbook (`docs/implementation-kit/07-runbook.md`, section 9).
