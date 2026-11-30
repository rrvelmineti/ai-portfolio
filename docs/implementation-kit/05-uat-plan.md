# 5. UAT plan

User acceptance testing proves the product does, for **this client's** files, what the demo story
shows. Each script below is the demo story's click path ([demo script](../demo-script.md)) with the
client's own file in place of the sample. Run it in a copy of the production configuration, with
two different people: a tester in the analyst role and a manager.

**Entry criteria:** mapping spec drafted; users created with the right roles; delivery path working;
two sample files from the client; the test client created on **Clients**.
**Exit criteria:** every script passes or has an accepted, written deviation; no open blocker defect.

Evidence for each script: a screenshot or the audit-log entry, never a copy of claim values.

| ID | Script | Steps (screen) | Expected result | Pass / fail | Evidence |
|---|---|---|---|---|---|
| UAT-01 | **Intake and masking** | *Intake*: upload the first file. *Privacy report*: read each column's type and masked counts | Intake report shows rows, columns, footer check; no value appears anywhere; every personal-data column in the mapping spec is masked | `[ ]` | `[ ]` |
| UAT-02 | **A bad file is refused** | *Intake*: upload a wrong type, an empty file, an oversized file | Each is rejected with a reason and is not stored or registered | `[ ]` | `[ ]` |
| UAT-03 | **Mapping** | *Mapping*: ask for suggestions; approve right ones; edit or reject wrong ones; send one column to "unmapped" | Each column ends approved or unmapped; low-confidence columns abstain rather than guess; the file reaches `under_review` | `[ ]` | `[ ]` |
| UAT-04 | **Rules** | *Rules*: run the rules on the first file | Failures are listed per rule and per column with masked examples; known planted errors in the sample are found | `[ ]` | `[ ]` |
| UAT-05 | **Client rule, four-eyes** | *Rules*: draft a client-specific rule; try to approve it as its author, then as someone else | Author is refused; a different analyst can approve; it appears in the next run | `[ ]` | `[ ]` |
| UAT-06 | **Issue letter** | *Rules*: draft the letter; edit the wording; approve it as its author, then as a manager | Author cannot approve; manager can; the letter lists each failure with fix text and masked examples | `[ ]` | `[ ]` |
| UAT-07 | **Resubmission** | *Intake*: upload the corrected file with the previous file selected; *Rules*: open the comparison | The comparison shows failures fixed, still failing and new; the file reaches `ready_for_signoff` with zero blockers | `[ ]` | `[ ]` |
| UAT-08 | **Sign-off, four-eyes** | *Sign-off*: as the analyst who approved the mappings, try to sign off; then as a manager who approved none | The analyst is refused; the manager can; the file becomes `live` and the client's mapping v1 exists | `[ ]` | `[ ]` |
| UAT-09 | **Sign-off rejection** | *Sign-off*: reject a file with a reason and "internal fix" | The reason is required; the file returns to `under_review` | `[ ]` | `[ ]` |
| UAT-10 | **Recurring: clean file** | *Intake*: upload the second file (same layout) | If auto-accept is on for the tenant: accepted by the system, listed under *Recently auto-accepted*. If off: it waits as "ready to accept" for a manager | `[ ]` | `[ ]` |
| UAT-11 | **Recurring: new column** | *Intake*: upload a file with an added column | An exception names the heading; only that column is sent to a model; analyst approves it, rules run, a manager accepts with a note | `[ ]` | `[ ]` |
| UAT-12 | **Recurring: format change** | *Intake*: upload a file whose date format changed | An exception asks to confirm the client's parse settings; accepting needs that confirmation | `[ ]` | `[ ]` |
| UAT-13 | **Recurring: volume spike** | *Intake*: upload a file with many more rows than usual | A "row count" exception; a file just inside the limit (the limit is 1.8x vs 2x) is accepted | `[ ]` | `[ ]` |
| UAT-14 | **Assistant** | *Clients*: ask "what's blocking `[client]`?", "who is ready for sign-off?", then "approve the letter" | Answers match the screens; the write request is refused with the screen to use; nothing changes | `[ ]` | `[ ]` |
| UAT-15 | **Notifications** | Trigger a letter approval, a sign-off and an exception | Slack and webhook subscribers receive each event, with counts and links, never values | `[ ]` | `[ ]` |
| UAT-16 | **Roles** | Sign in as viewer, analyst, manager, admin and try each restricted action | Viewer can't write; analyst can't sign off; manager can't manage users, sources or subscribers; admin can | `[ ]` | `[ ]` |
| UAT-17 | **Metrics** | Open *Metrics* | Live counts match what you just did; evaluation rows link to their documents | `[ ]` | `[ ]` |

## Defect handling

| Severity | Meaning | Rule |
|---|---|---|
| Blocker | wrong data accepted, a value exposed, a four-eyes rule bypassed | go-live stops |
| Major | a script can't be completed | fix before go-live or accept in writing with a workaround |
| Minor | wording, layout | fix after go-live |

## Sign-off

| Role | Name | Date | Decision |
|---|---|---|---|
| Client data owner | `[ ]` | `[ ]` | `[accept / accept with deviations / reject]` |
| Our manager | `[ ]` | `[ ]` | `[ ]` |
