# 0027 · Audit tamper evidence, key rotation, delivery guarantees, recovery and load

Status: accepted

## Context

QA phase C2 asked for evidence on the operational side: that outbound integrations deliver once, that an
outage recovers cleanly, that the audit log is tamper-evident (backlog issue #15), that the file key can be
rotated, that a restore works, and that the app holds up under load.

## Decisions

**1. Audit hash chain, by trigger.** Each tenant has a chain (platform events one more). A `BEFORE INSERT`
trigger sets `chain_key`, `chain_seq`, `prev_hash` and `hash` (SHA-256 over the previous hash and the row's
fields) under a per-chain advisory lock, so every insert path is chained whoever writes, and concurrent writers
get one unbroken sequence. A head table holds each chain's newest `(seq, hash)`, which exposes deleted newest
rows. The 7-day retention prune leaves an **anchor** (the newest pruned row's seq and hash), so a chain still
verifies after a prune. The trigger functions are `SECURITY DEFINER` and the app role has no privilege on the
head or anchor tables, so it cannot rewrite them. `auth.verify_audit_chain()` recomputes every chain and
reports the first bad row and the kind of break (edited, link broken, rows missing, newest rows missing,
head missing); exposed as `python -m ai_platform_auth.audit_chain verify` and a superadmin endpoint.
Existing rows were chained by the migration. A database owner can still rewrite a whole chain consistently, so
the **head of each chain is published outside the database** by the nightly `Audit verify` workflow (an
artifact, 90 days) and the next run checks that the previous head is still in the chain. Tests (real Postgres)
edit a row, rewrite a row and its hash, delete a middle row, delete the newest rows, remove the head, prune and
verify, write concurrently from four connections, and forge a whole chain (caught only by the published head).

**2. File-key rotation.** `CLAIMS_FILE_KEYS` was already a list (first encrypts, all decrypt). `rewrap`
re-encrypts what the key wraps (file data keys, webhook subscriber secrets, watch-folder credentials) under the
first key, idempotently, all or nothing, with a `--dry-run` and `--check`, so an old key can then be removed.
Raw files and rows are encrypted by per-file data keys and are never rewritten. Runbook section 7.

**3. Delivery: at least once, never twice at the same time.** A concurrency test showed two workers sending
one event twice. A worker now locks the outbox row (`SKIP LOCKED`) and holds a five-minute lease while it
sends. The reference receiver keeps the `X-Claims-Delivery` ids it has seen, so an event resent after a lost
answer is acted on once. Outage tests use a real HTTP receiver taken down and brought back: retries back off,
nothing is lost, the outbox drains without duplicates. A model-provider outage leaves the manual path (ADR 0025).
A recorded local drill is in `docs/recovery-drill.md`.

**4. Live integration checks** run on request in GitHub Actions with the repository's secrets, verifying each
destination once and the same event again (`docs/integration-checks.md`). GitHub dispatch uses the workflow's
built-in `GITHUB_TOKEN` (`actions: write`) against a throwaway target workflow. A check without credentials is
reported SKIPPED, never faked.

**5. Backup and restore** are rehearsed on Neon (a branch at a past timestamp, row counts, chain check, then
deleted) and the result is documented, including what the free plan cannot do (`docs/backup-and-restore.md`).

**6. Load** is tested with locust against a local stack (Postgres 16, the app under the least-privilege role as
one uvicorn process), never the free live host: 20 users for 10 minutes across the read screens and an upload
path. Targets: zero errors, read p95 under 1 s. Result: 5,997 requests, 0 failures, read p95 25 ms
(`docs/load-test-results.md`).

## Consequences

- Audit inserts now take a per-tenant lock: writes for one tenant are serialised (they were cheap and short).
- A broken chain is a possible incident, not a routine fault; the runbook says not to "repair" it.
- The load figures describe one process on a 4-CPU machine, not the 512 MB free host.
- Restores are only as good as the provider's history window; long-term backups stay a production gap unless
  the rehearsal shows otherwise.
