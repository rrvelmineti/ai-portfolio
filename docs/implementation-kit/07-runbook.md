# 7. Runbook

For whoever is on call. Six scenarios, each: **what you see**, **why it happens**, **what to do**,
**what not to do**, **when to escalate**. Commands run from the repository with the environment of the
deployment; they print counts and codes, never a value or a secret. Contacts and timings in
`[brackets]` are for the client's delivery team to fill in.

Quick triage: `GET /readyz` (is the app and its database up), the **Metrics** screen (AI calls and
failures), the **Clients** assistant ("what is blocking client X?" shows the same facts as the screens),
and the audit log.

## 1. Model outage or quota exhausted

**See:** mapping suggestions come back as heuristics and retrieval only, or the mapping screen says
suggestions are unavailable; a recurring file stays `masked` with a "Suggestions unavailable" reason;
requests answer 429 "limit reached"; Metrics shows AI calls failing.

**Why:** the provider is down or rate-limiting (free tiers do), or a configured usage cap
(`DEMO_AI_*` in the demo, `[caps]` here) was reached. The gateway retries, then falls back along the
alias chain (Gemini then Groq), then gives up.

**Do:**
1. Check the provider's status page and the Metrics failure count to tell outage from cap.
2. Nothing is lost: files are kept and the analyst can map the columns by hand on the Mapping screen,
   or retry later.
3. If a cap was reached on purpose, wait for the reset; if it is too low for real load, raise it by
   configuration after a manager agrees.

**Don't:** switch to an unapproved provider, or paste file contents into a public chatbot to "get
unblocked".

**Escalate:** outage longer than `[2 h]` in a delivery window, or a cap that blocks a client deadline.

## 2. Guard model unavailable (the injection classifier)

**See:** every model call is refused with a guardrail error; mapping and assistant calls fail; the
app itself stays up and rule checks still work.

**Why:** the safety classifier (`GUARD_ML_CLASSIFIER`, or the LLM classifier in the light profile) is
enabled but its files are missing or fail their checks, or its model is unreachable. The platform
**fails closed**: no classifier means no model call.

**Do:**
1. Confirm in the logs that the block is the classifier, not the provider.
2. Restore the model files from the pinned artifact (revision and hash are in ADR 0007) and restart;
   verify with a harmless test question.
3. Meanwhile continue with manual mapping; rules, letters and sign-off don't use a model.

**Don't:** turn the classifier off to "get it working". If it must be disabled for a documented
reason, that is a manager's decision recorded in writing, and it is re-enabled before the next file.

**Escalate:** immediately if anyone has bypassed it.

## 3. Watch-folder failure

**See:** no new files from a client at the expected time; the source shows an error on **Clients**; the
assistant answers "which watch folder is failing?" with the source and its last error; a poll reports
failures.

**Why:** credentials expired or rotated, the host key changed, the path moved, the network path
closed, a file is still being written (it is skipped until its size settles), or a bad file was
rejected at intake.

**Do:**
1. Read the source's last error (a short code, never the credential).
2. **Poll now** on the source (`POST /sources/{id}/poll`) or `python -m claims_onboarding.ingestion poll --source ID`.
3. Credential or host-key problems: an admin updates the source (the secret is replaced, never shown).
4. A file the client sent but we did not take: ask them to confirm it finished uploading; or upload it
   by hand on **Intake**, which runs the same checks.
5. A poll that died leaves a claim that expires after 15 minutes; a half-finished move is retried on
   the next poll. Don't clear ledger rows by hand.

**Don't:** widen `ALLOWED_SOURCE_HOSTS` to "make it connect" without the security owner's approval.

**Escalate:** a missed file past the client's deadline, or repeated host-key changes (possible
tampering).

## 4. HubSpot drift

**See:** a deal's stage, counts or link don't match the product; or an error from `crm setup`.

**Why:** someone edited a deal by hand (the next sync overwrites it), a sync row went dead (token
missing or revoked, tenant not enabled), or the pipeline was changed in HubSpot.

**Do:**
1. Check `HUBSPOT_TOKEN` and `HUBSPOT_TENANT` are set for this tenant only (nothing syncs otherwise).
2. `python -m claims_onboarding.crm setup` (idempotent) to restore properties and pipeline stages.
3. `python -m claims_onboarding.crm reconcile [--client CODE]` re-syncs stage, counts and link.
   It is the repair for drift.
4. Dead sync rows: fix the cause, then `python -m claims_onboarding.notify retry`.

**Don't:** move a deal by hand to "fix" it, or print the token to debug.

**Escalate:** a token that must be rotated (do it in HubSpot's developer platform, then update the secret).

## 5. Slack failure

**See:** no Slack messages for letters, sign-offs, exceptions or the daily digest; the Metrics or logs
show failed deliveries; the assistant lists "dead-lettered notifications".

**Why:** `SLACK_WEBHOOK_URL` is missing, revoked or not a `hooks.slack.com/services/...` URL (nothing else
is accepted), or Slack was down. Deliveries retry three times quickly, then with growing delays, and are
marked dead after 8 attempts or at once on a final answer (a 4xx other than 408/429, a redirect). A failed
delivery never blocks onboarding.

**Do:**
1. Test the webhook from the product's own test action or a manual post.
2. Fix the secret, then `python -m claims_onboarding.notify retry`; pending events also resend when the app
   starts.
3. For missed counts, run `python -m claims_onboarding.recurring digest --hours 48` once.

**Don't:** put the webhook URL in a ticket, chat or log; it is a secret.

**Escalate:** if a manager decision (a sign-off needing action) was missed because a message never arrived.

## 6. Privacy block

**See:** a file stays at `received` and can't move to `masked`; the privacy report shows a column as
personal data that should not be, or a personal-data column that was not masked; a mapping suggestion
for a column says "withheld"; a model call is refused for containing personal data or an injection pattern.

**Why:** masking is default-deny: a column stays unmasked only if positively known safe, and a file can
only reach `masked` with a privacy report. A "withheld" column was held back from the model because it may
hold identifiers.

**Do:**
1. Open the **Privacy report** (columns, types, counts, never values).
2. Wrong type: correct it (`PATCH /files/{id}/pii-classifications`); the file is re-masked and the
   correction is kept for this client's next files (audited).
3. Genuinely sensitive column: map it by hand; leave it withheld from the model.
4. If real personal data appears where only synthetic data is allowed, **stop**: quarantine the file, tell the
   security owner, do not forward it, and follow the client's incident process.

**Don't:** override a block by editing the database, or copy masked-looking values elsewhere.

**Escalate:** any unmasked personal-data column, always.

## 7. Rotate the file-encryption key

**When:** on a schedule, when a person who knew the key leaves, or if the key may have leaked.
`CLAIMS_FILE_KEYS` wraps each file's data key and the sealed webhook and watch-folder credentials.
Raw files and parsed rows are encrypted by the per-file data keys, so they are never rewritten.

**Do:**
1. Generate a new key (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`)
   and put it **first** in the list: `CLAIMS_FILE_KEYS=<new>,<old>`. Deploy. New data is now wrapped
   with the new key; old data still reads with the old one.
2. Run `python -m claims_onboarding.ingestion rewrap --dry-run`, then `python -m claims_onboarding.ingestion rewrap`
   (owner database URL). It re-encrypts everything under the new key, is safe to repeat, and writes one
   audit row. If it reports values it cannot read, the key they were written with is missing from the list:
   add it back, run again, and only then continue.
3. `python -m claims_onboarding.ingestion rewrap --check` exits 0 and says "old keys can be removed".
4. Remove the old key from `CLAIMS_FILE_KEYS`. Deploy. Confirm one file opens and one webhook test delivers.

**Don't:** remove the old key before step 3; stored values written with it become unreadable.
`CLAIMS_HASH_KEYS` rotates differently (hashes record which key made them; keep old keys listed).

## 8. Audit log verification fails

**See:** the nightly "Audit verify" workflow fails and opens an issue; or `python -m ai_platform_auth.audit_chain verify`
exits 1; or `GET /auth/audit/verify` (superadmin) reports a chain that is not ok.

**Why:** a row was edited or deleted (the report names the first bad row and the kind of break), or the
head published by the previous run is no longer in the chain (someone rewrote a chain consistently).
This is a possible tampering incident until explained; it is not a routine fault.

**Do:**
1. Read the report: chain (the tenant id, or all zeros for platform events), first bad row id, reason.
2. Stop writing to the database if you suspect compromise; preserve the evidence (do not "repair" rows).
3. Compare with a restore from before the break (runbook 9): the same chain on the restored copy shows
   what the rows were.
4. Rotate the owner database credentials and review who had owner access.

**Don't:** re-chain or delete rows to make the check pass. After a legitimate prune the chain still
verifies (the retention job leaves an anchor); if verification fails only after a prune, report it as a bug.

## 9. Restore the database

**See:** data loss or a bad change that must be undone.

**Do (Neon, point in time):** see `docs/backup-and-restore.md` for what the plan allows and the last
dated check. In short: create a branch from the default branch at a timestamp inside the history
window, inspect it (row counts, `auth.verify_audit_chain()`), then either copy the data you need or
repoint the app at the branch. The "Neon restore check" workflow rehearses exactly this and deletes its
branch afterwards.

**Don't:** restore over the live branch without first taking a branch of the current state.

## 10. A webhook receiver is down, or events are stuck

**See:** deliveries retrying with growing delays; the outbox has pending rows with `last_error` codes.

**Why:** the receiver is down or refusing. Delivery retries three times quickly, then with growing
delays (5 minutes doubling, capped at 6 hours), and marks the event dead after 8 attempts.

**Do:** fix the receiver; pending events send by themselves on the next round, on app start, or with
`python -m claims_onboarding.notify retry`. Delivery is at least once: a delivery that was received but
whose answer was lost is sent again with the same `X-Claims-Delivery` id, so a receiver that must act once
keeps the ids it has seen (the reference receiver does). Two workers never send one event at the same
time. `docs/recovery-drill.md` is a recorded run of an outage and recovery.

**Escalate:** events marked dead that matter (replay by re-running the action that produced them).

## Evidence and records

Record each incident with time, scenario number, the action taken and who did it. The audit log already
holds the state changes; do not paste values into the incident record.
