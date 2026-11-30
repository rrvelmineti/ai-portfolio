# Implementation kit: onboarding a health plan client with this product

What a delivery team would use to take a real client from kickoff to hypercare with
**claims onboarding**. It is written for this product (its screens, commands, roles and
statuses), not generic consulting boilerplate. Nothing here has been used on a real client: the
product runs on synthetic data, and every duration, threshold and contact below is a **template
value in `[brackets]`** to replace with the client's own.

| # | Document | Use it to |
|---|---|---|
| 1 | [Discovery questionnaire](01-discovery-questionnaire.md) | learn what the client sends, how, and who owns it |
| 2 | [Solution design](02-solution-design.md) | agree the architecture, data flow and controls |
| 3 | [Data mapping spec](03-data-mapping-spec-template.md) | record, per client, how each column maps to the dictionary |
| 4 | [Project plan](04-project-plan-template.md) | schedule the phases and gates |
| 5 | [UAT plan](05-uat-plan.md) | prove it works, with scripts taken from the demo story |
| 6 | [Go-live checklist](06-go-live-checklist.md) | decide go / no-go |
| 7 | [Runbook](07-runbook.md) | operate it: six failure scenarios, each with symptom, cause, action |
| 8 | [Hypercare plan](08-hypercare-plan.md) | support the first weeks after go-live |
| 9 | [RACI](09-raci.md) | settle who decides and who does what |

Product facts these documents rely on, with the document that proves each:

- Statuses and who may move a file between them: [ADR 0009](../decisions/0009-claims-data-model.md),
  and the manager role in [ADR 0021](../decisions/0021-showcase-and-guest-manager.md).
- What a model sees (headings and masked samples only): [ADR 0012](../decisions/0012-claims-privacy-masking.md),
  [ADR 0013](../decisions/0013-claims-ai-mapping.md).
- Watch folders: [ADR 0016](../decisions/0016-claims-watch-folders.md). Letters, Slack and webhooks:
  [ADR 0017](../decisions/0017-claims-letters-and-notifications.md). HubSpot: [ADR 0018](../decisions/0018-claims-hubspot-sync.md).
- The assistant: [ADR 0019](../decisions/0019-claims-assistant.md). Recurring files and auto-accept:
  [ADR 0020](../decisions/0020-claims-recurring-feeds.md).
- Measured results and their limits: the [case study](../case-study.md).

**What this kit does not cover:** real PHI, a BAA, production hosting, SSO, X12 837 input. They are
listed in the case study as what production would add; treat them as separate workstreams.
