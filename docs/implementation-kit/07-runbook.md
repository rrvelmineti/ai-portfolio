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

## Evidence and records

Record each incident with time, scenario number, the action taken and who did it. The audit log already
holds the state changes; do not paste values into the incident record.
