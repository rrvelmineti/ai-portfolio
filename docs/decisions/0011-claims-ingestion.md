# 0011. Claims ingestion: safe intake, envelope encryption, keyed row hashes, detection

- Status: Accepted. The hosted raw-file store is an **open question** (below).
- Date: 2026-11-28

## Context

Phase 3a lets an analyst upload a client's claims extract. The file is untrusted input
and full of PHI: names, dates of birth, member IDs. We must:
- check it before anything parses it;
- store it encrypted;
- parse any of our 20 synthetic layouts reliably;
- show the analyst what was detected, and let them correct it.

Phase 3b adds SFTP drops and S3 watch folders, so the design needs a source interface now.

## Decision

### One pipeline, many sources

`FileSource.fetch()` yields `IncomingFile(filename, bytes, source, received_by)`. Only
`UploadSource` exists now. Phase 3b's sources feed the same `ingest()`.

### Intake order: check, then parse, then store

1. **Safety checks on the raw bytes.** Every failure is reported together.
   - **Size:** at most `CLAIMS_MAX_UPLOAD_BYTES` (default 20 MB), and at most 100,000
     rows.
   - **Filename:** no path separators, `..`, control characters or NUL. Only a cleaned
     display name is kept; storage keys are random UUIDs.
   - **Extension:** `.csv`, `.txt`, `.tsv` or `.xlsx`.
   - **Content sniffing:** the extension isn't trusted.
     - Executables, PDFs and archives are refused by their magic bytes.
     - Text needs text content: no NULs, almost no control bytes.
     - `.xlsx` must be a real workbook, and its content must match its extension.
   - **Zip-bomb guard,** before openpyxl (read-only) opens a workbook: at most 200 parts,
     at most 100 MB uncompressed, no part compressed more than 100:1.
   - **Exact duplicate:** the same SHA-256 for the same client is rejected and audited.
2. **Parsing** with the client's saved overrides.
3. **A rejection** writes only an `intakes` row with its reasons. The raw bytes are never
   stored, and no `files` row exists, so a rejected file never enters the status machine.
4. **On success:**
   - the raw file is encrypted and stored;
   - the file is registered at `received` with its headers;
   - every row is stored encrypted;
   - the intake report is saved.

   If the database step fails, the stored object is deleted.

### Detection, with per-client overrides

| Setting | How it's detected |
|---|---|
| Encoding | **BOM → strict UTF-8 → strict cp1252 → latin-1** (last resort, reported as a fallback). cp1252 covers curly quotes and the euro sign. For a file with no bytes in 0x80–0x9F, cp1252 and latin-1 read identically and the report says so, which is why our latin-1 synthetic file shows as cp1252. |
| Delimiter | comma, pipe or tab: whichever gives the most rows with the same field count |
| Header offset | the first row with the body's field count and 2+ non-empty cells (title lines skipped) |
| Footer | a last row starting `TOTAL`, `GRAND TOTAL` or `TRAILER`; its numbers are reconciled with column sums in the report |
| Sheet (`.xlsx`) | the first sheet with data |

- **Overrides:** any setting can be overridden with `PATCH /files/{id}/parse-overrides`.
  The file is re-parsed while it's at `received`, and the override is **saved on the
  client** (`clients.parse_overrides`) and applied to that client's next files.
- **Grants:** re-parsing replaces `file_columns` and `file_rows`. Those are the only tables
  where the app role may DELETE: both are derived from the raw file and are
  unreferenced at `received`.
- **Result:** all 20 synthetic files parse with detection alone, to exactly their manifest
  rows and headers.

### Envelope encryption (the original app's Fernet approach, extended)

- **A fresh Fernet data key per file** encrypts the raw file (object storage) and **every
  parsed row** (`file_rows.data`, ciphertext).
- **Only the wrapped data key is stored.** It's wrapped by the key-encryption key from
  `CLAIMS_FILE_KEYS`.
- **Rotation:** the old app's `MultiFernet` pattern. The first key encrypts and every
  listed key decrypts, so rotating means adding a new first key. A non-Fernet secret of
  32+ characters is derived with SHA-256.
- **Never in clear text** in Postgres or logs: raw values. The intake report holds counts,
  row and line numbers and column names only. A test scans every text and JSON column in
  `claims` and `auth`, and the captured logs, for a sentinel value from an uploaded file.
- **For Phase 4:** `file_rows.masked` (JSONB) stays null until then.

### Keyed hashes, never plain SHA-256, for rows

- **Exact-row duplicates and near-duplicate files** use HMAC-SHA256 with a **per-tenant**
  key derived from `CLAIMS_HASH_KEYS`: HMAC(secret, tenant id).
  - Claim rows are low-entropy PHI, so a plain hash could be brute-forced back to the row.
  - The same row in two tenants hashes differently.
- **Rotation:** the first key is current, older keys still match. Each hash stores the
  fingerprint of the key that made it, so comparisons use the right key.
- **Exception:** the file-level SHA-256, used for exact duplicates, stays plain. It covers
  the whole file.
- **Near-duplicate:** the same rows as an earlier file of the client, under a different
  name or with different bytes (e.g. CRLF line endings). It's accepted and flagged in the
  report.

### Formula injection

- **Flagged:** any value starting with `= + - @`, a tab or a carriage return. It's
  reported by position only.
- **Not flagged:** plain and currency-formatted numbers (`-15.00`, `+5`, `-$1,234.50`).
- **Exports:** `neutralise_for_export()` prefixes `'`, ready for any export.

### Storage and retention

- **`ObjectStore`** has two implementations:
  - `LocalStore`, a folder, for development and tests;
  - `S3Store` (boto3), for S3-compatible storage. Keys are validated against
    `<tenant>/<uuid>.bin`.
- **docker-compose (`claims` profile)** runs an S3-compatible store for local
  development.
  - **MinIO no longer publishes community images:** Docker Hub reports the repository
    doesn't exist, and quay.io returns 401. The compose service uses Bitnami's last legacy
    MinIO build, `bitnamilegacy/minio:2025.7.23`, pinned by digest.
  - It gets no security updates, so it's bound to localhost and for development only.
  - If it goes away, the replacement is **SeaweedFS** (S3 API, Apache-2.0, actively
    published).
  - `S3Store` was exercised against it with put, get and delete.
- **Retention:**
  - raw files are deleted after `CLAIMS_RAW_RETENTION_DAYS` (default 30) by
    `python -m claims_onboarding.ingestion purge`, an owner job;
  - each deletion sets `files.raw_deleted_at` and writes `claims.raw_file.deleted`;
  - parsed rows stay, encrypted;
  - a file whose raw object is gone can no longer be re-parsed.
  - The purge is scheduled in the nightly workflow, gated on `CLAIMS_STORAGE`.

### Open question: the hosted raw-file store

It must be free with no card. The likely choice is **Supabase Storage**: free tier, no
card, S3-compatible endpoint, so `S3Store` works unchanged with an endpoint URL and keys
in host settings. It would be decided together with the claims app's hosting. Until then,
uploads exist only locally and in tests; the hosted demo seeds metadata-only files.

### API

| Endpoint | What it does |
|---|---|
| `POST /clients/{id}/files` | multipart upload (replaces Phase 1's JSON registration; the seed keeps metadata-only registration); 201 with the report, or 422 with the rejection report |
| `GET /intakes/{id}`, `GET /files/{id}/intake` | the intake report; viewing it is audited |
| `PATCH /files/{id}/parse-overrides` | re-parse with overrides, saved on the client |

- All of these are analyst and above (viewer gets 403), tenant-scoped (another tenant
  gets 404) and audited.
- Uploads answer 503 until `CLAIMS_FILE_KEYS` and `CLAIMS_HASH_KEYS` are set.
- `/ui/intake` is a minimal self-contained screen (strict CSP) over the same API.

## Consequences

- **A database dump without the keys** reveals no claim values. The raw file needs both
  the object store and `CLAIMS_FILE_KEYS`.
- **Two key secrets** to manage, with documented rotation. Losing `CLAIMS_FILE_KEYS`
  loses every file and row, so it must be backed up as carefully as the database.
- **Ciphertext costs space:** Fernet adds about 33% over base64 plus per-row overhead.
  That's fine at our sizes (100k rows at most).
- **Footer totals are a real check.** In the synthetic Harborview week-2 file, planted
  blank billed amounts make the client's TOTAL disagree with the rows, and the report
  shows it.
- **Phase 4** reads `file_rows.data`, masks it and fills `masked`. **Phase 3b** adds
  sources only.
