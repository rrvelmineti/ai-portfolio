# 0017. Claims issue letters, resubmission comparison and notifications

- Status: Accepted
- Date: 2026-11-29

## Context

When the rules find problems, the client needs a clear letter, the team needs to know, and
the corrected file has to be compared with the one before. The old app had the shape of
this (findings grouped by rule in the client's own column names, example lines, a how-to-fix
sentence per rule type, and a fixed/open/new/regressed comparison); Phase 7a ports it onto
the new data model. Two things make it risky: the letter goes **outside** the building, and
notifications go to **third-party services** (one of them a public repository).

## Decision

### Letters (`letters/`, table `issue_letters`, migration 0007)

- **Facts and wording are separate.** A letter's content is system facts (rule, severity,
  the client's column heading, failed-row count, up to three example row numbers) plus a few
  texts an analyst may edit: the opening, each "how to fix", the closing. Facts can't be
  edited. **No claim value appears in a letter, not even masked**: it names columns and rows,
  not what is in them.
- **Versioned.** The template has a version (`1`); each draft stores it. Every edit is a new
  revision (`issue_letter_revisions`) with its author; the audit log records which fields
  changed, never the wording.
- **Approval is the only way to `issues_sent`.** The analyst (or manager) drafts; a manager
  approves. `rules_run -> issues_sent` is no longer a plain transition. The approver may not
  be anyone who wrote any revision, the drafter included. Approval freezes the HTML and PDF
  and stores them with the file, then moves the file; all audited.
- **Sign-off rejection goes through a letter too.** A rejection with "the client must
  resubmit" records the decision, drafts a letter prefilled with the reason (written by the
  system, so the rejecting manager hasn't "edited" it), and leaves the file at
  `ready_for_signoff` until that letter is approved. No second sign-off decision is possible
  while a letter is pending.
- **Stale letters are refused.** The draft stores a fingerprint of its facts; if the rules
  were run again since, approval fails and the letter must be drafted again.
- **Escaping.** HTML is built with every dynamic string escaped (client headings, rule texts,
  edits), has no script or external resource, and is served with a restrictive CSP,
  `nosniff` and as an attachment. PDF text goes through XML escaping (ReportLab reads markup).
  Tested with a heading of `<script>alert(1)</script>`.
- **PII gate on approval.** The detector (Presidio, HIPAA Safe Harbor entities) reads the
  final text, edits included, and blocks approval, naming the kinds found (never the text).
  Numbers (rows, counts) are typed integers, not text, so they aren't read. Client headings
  and rule labels are checked for the structured kinds only (emails, phones, identifiers):
  a heading like "Patient Birth Dt" reads as a person to a name recogniser, and blocking
  every such client would make the gate useless. Everything an analyst can type is checked
  for every kind.
- **PDF** uses ReportLab (BSD) at runtime; `pypdf` (BSD) reads PDFs back in tests.

### Resubmission comparison (`letters/compare.py`, table `file_comparisons`)

- Computed when the rules run on a file that has `previous_file_id`, stored with the file
  (replaced on a re-run), shown on the Rules screen.
- Matched **by rule** (`rule_key`, stable across versions) and the client's own heading, not
  by row: rows renumber between files. Buckets: **fixed**, **still open** (before and after
  counts), **new** (never failed in this client's earlier files) and **regressed** (failed
  earlier, passed in the file just before). Also row count change and columns added,
  removed or remapped. Counts and headings only. Per-row matching is a later option.

### Notifications (`notify/`, tables `outbox`, `webhook_subscriptions`)

- **Events:** `file.received`, `file.issues_sent`, `file.ready_for_signoff`, `file.live`,
  emitted from the two places a file's status is set. A payload is built from an allow-list:
  ids, client code, status, counts, a link. No row data, rule text or heading.
- **Outbox.** The event is written in the same transaction as the change, delivered after
  commit on a background thread, and retried: three quick attempts with backoff (1 s, 4 s),
  then a later `next_attempt_at` (exponential, capped), `dead` after 8 attempts or at once on
  a final answer (4xx other than 408/429, a redirect, a refused host). Pending events are
  **resent when the app starts** and by `python -m claims_onboarding.notify retry`. A failed
  delivery is logged as a code and **never blocks** the workflow.
- **Slack:** an incoming webhook from `SLACK_WEBHOOK_URL`; only `https://hooks.slack.com/
  services/...` is accepted; the URL is never stored, logged or echoed.
- **Signed subscribers:** an admin adds a URL; the server generates the shared secret and
  shows it once; URL and secret are sealed (the URL can itself be a secret). Requests carry
  `X-Claims-Signature: t=<unix>,v1=<HMAC-SHA256 of "t.body">`; receivers compare in constant
  time and reject timestamps more than five minutes off. `notify/receiver.py` is the
  reference receiver and the test double.
- **No redirects, no SSRF.** Outbound webhooks don't follow redirects (a 3xx is a failure).
  Subscriber URLs get the same address guard as watch folders (ADR 0016) when they are
  created and on every delivery; Slack and GitHub are fixed public hosts.

### Automation

- `file.issues_sent` also starts a GitHub Actions workflow (`claims-followup.yml`) with the
  `workflow_dispatch` API, which creates a follow-up issue due in **three business days**.
  The token is fine-grained, for this repository only, with **Actions: write** only and a
  90-day expiry; it lives in the environment. Because the repository is public, the inputs,
  and so the issue, are only the client code, the file id, counts and the link;
  `scripts/followup_due.py` validates them (exact shapes, `fullmatch`) and refuses anything
  else; inputs reach the script through the environment, not shell interpolation.
- **Alternatives.** n8n (self-hosted) fits when the team already runs it. **Power Automate**
  is the enterprise equivalent: a flow with an HTTP trigger (it can verify the HMAC
  signature in an expression) and a "create task" action, with premium connectors and
  tenant policies. The signed webhook is the integration point for both.

## Consequences

- Sending anything to a client now needs two people, and the audit log shows who wrote and
  who approved. The PII gate can refuse a good letter (a false positive in free text); the
  analyst rewords it.
- Existing flows change: `rules_run -> issues_sent` is letter-only, a rejected sign-off no
  longer moves the file immediately, and the demo story's client 2 gets its letter drafted
  and approved at seed time.
- Delivery is at-least-once: a receiver may see the same event twice (`X-Claims-Delivery`
  and the payload `id` identify it).
- The follow-up workflow can only be exercised live once it is on the default branch.
- **Not done:** AI-worded letters with the old number fact-check (later), per-row
  comparison, a UI for subscribers (API only), per-tenant Slack channels.
