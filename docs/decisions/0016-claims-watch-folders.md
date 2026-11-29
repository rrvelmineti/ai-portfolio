# 0016. Claims watch folders: outbound SFTP and S3 pulls through the normal intake

- Status: Accepted
- Date: 2026-11-29

## Context

A client's claims files should arrive on their own, from an SFTP folder or an
S3-compatible bucket, and go through exactly what an upload goes through (safety checks,
duplicate detection, parsing, encryption, masking, intake report). The admin who sets a
source up types in a host name and credentials, so the feature is a way to make our
server open connections to places someone else chose, with someone else's secrets. That
drives most of the decisions below.

## Decision

### One pipeline, two more sources

- `SftpSource` and `S3Source` implement the existing `FileSource` interface and hand
  `IncomingFile`s (with `source = sftp | s3`) to `pipeline.ingest`. Nothing downstream
  knows how a file arrived. The source is stored on the intake and in the audit log and
  shown as a badge on the Intake screen.
- **Outbound only.** We connect to the client's server; we run no SFTP server and open
  no inbound port. The hosted demo has no poller.
- **Polling**, not events: `python -m claims_onboarding.ingestion poll [--source ID]`
  (what a scheduler runs) and a **Poll now** button (`POST /sources/{id}/poll`).
  Per-run limits: files taken (default 20), a network timeout, and retries with backoff
  for transient errors (never for refusals, a wrong host key or a wrong password).

### Sources are tenant-scoped configuration

- Tables `file_sources` (per client) and `source_objects` (the ledger). Only admins
  create and edit; analysts can list, read the ledger and poll; every change is audited
  with the names of the changed fields and never a value.
- **Credentials** are sealed with the same envelope keys as raw files
  (`FileKeys.seal`), accepted as write-only `SecretStr`s, never returned (the API says
  `has_credentials`), never logged, and stripped from validation errors.
- **A stored credential can't be redirected.** Changing the host, port or user name
  (SFTP) or the endpoint, bucket or region (S3) requires entering the credentials again,
  so an admin can't point an existing password at a server of their choosing.

### SSRF guard (`ingestion/netguard.py`)

- When a source is created or changed, and again before every connection, the host is
  resolved and **refused if any address isn't globally routable unicast**: loopback,
  private (RFC 1918), link-local (including 169.254.169.254), carrier-grade NAT,
  unique-local, multicast, reserved, unspecified, in IPv4 and IPv6, including IPv6 forms
  that embed an IPv4 address (mapped, 6to4, Teredo, NAT64, `::/96`). Decimal, hex and
  octal spellings of an address are refused by the same rule.
- **The checked address is the connected address.** SFTP connects to the address it
  checked (no second lookup), and for boto3 every name resolved inside
  `guarded_network()` is checked and pinned for that thread, so a hostname can't be
  answered differently between the check and the connection. Environment proxies are
  switched off for the S3 client: a proxy would do the lookup itself.
- `ALLOWED_SOURCE_HOSTS` (exact names or addresses, no wildcards) lifts the rule for
  named hosts. The local demo sets it to its compose services; hosted deployments leave
  it empty. `http://` endpoints are only accepted for those hosts. Error messages never
  say which address a name resolved to.

### SFTP host keys are pinned

- Each SFTP source stores the server's public key (an `ssh-keyscan` line, validated at
  creation). On connect, the handshake runs and the key is compared (constant time)
  **before any password or key is sent**; a different key fails with
  `host_key_mismatch`. The accepted key types are limited to the pinned algorithm.
  There is no trust-on-first-use in the product; only the local demo's seed script does
  that, over its private compose network.

### Remote names are untrusted

- Only the configured folder or prefix is listed: no recursion, regular files only
  (directories and symlinks are ignored; S3 uses `Delimiter="/"`), and an optional file
  pattern.
- Each name goes through the same rules as an upload (`clean_filename`) and is also
  refused if it starts with a dot or contains a separator, control character or `..`.
  Refused names are counted (`skipped_unsafe`), never fetched.
- Moves to `processed/` and `rejected/` build their destination from a single, safe path
  segment under the source folder (`confined`, `confined_key`); anything else raises and
  the file is only tracked. A name collision gets a suffix instead of overwriting.

### The ledger makes it idempotent

- `source_objects` is unique on (tenant, source, path, size, version), where the version
  is mtime (SFTP) or ETag (S3). A file already in the ledger is never ingested again,
  across restarts, even if it's put back.
- The same bytes under another name are caught by the SHA-256 check: outcome
  `duplicate`, no new intake.
- A per-source claim (`polling_since`, stale after 15 minutes) keeps two polls from
  working on the same source; a poll that died leaves a claim that expires.
- **Order:** record and ingest first (committed), then move the remote file. A crash
  between the two leaves a ledger row without `moved_to`; the next poll retries the move
  and does not re-ingest.

### Moves

- Accepted files move to `processed/`, rejected files to `rejected/` with
  `<name>.reason.txt` holding the intake report's reasons (SFTP: `posix_rename`; S3:
  copy, then delete). If moving isn't allowed (read-only account), the file is **tracked
  only**: ingested once, left in place, and never pulled again.
- **Partial files:** a file is a candidate only if its size and mtime/ETag are unchanged
  between two listings a few seconds apart (`CLAIMS_POLL_SETTLE_SECONDS`, default 3),
  so a file still being uploaded is skipped and taken on a later run.
- Files over the intake size limit are rejected from the listing's size without being
  downloaded; reads are capped.
- Pulled files are attributed to a per-tenant inactive `system:poller` user.

## Consequences

- **Good:** one pipeline for every source; credentials and addresses can't be turned
  against us by a typo or an admin account; a restart, a double poll or a half-written
  file can't create a duplicate intake.
- **Cost:** `paramiko` (LGPL-2.1, used as an imported library only) and `boto3` are
  runtime dependencies; `moto` and `types-paramiko` are dev-only.
- **Limits:** polling means latency up to the interval (default 15 minutes). The
  hosted demo can't show it (no poller, and its network policy refuses private hosts by
  design); the local demo does. SFTP over IPv4-only Docker and a pinned `amd64`-only
  `atmoz/sftp` image mean Apple-silicon machines run it under emulation. S3 sources
  refuse any endpoint that isn't https unless the host is allow-listed, so a local store
  needs `ALLOWED_SOURCE_HOSTS`.
- **Not done:** key rotation UI (an admin edits the pinned key through the API),
  per-source file-size limits, a poller service in the demo compose file ("Poll now"
  only).
