# 4. Project plan template

Durations are **placeholders for the delivery team to replace**; none is a measured figure from this
project. Gates are real: the product enforces the status order and the four-eyes rules.

| Phase | Typical contents | Duration | Owner | Exit gate |
|---|---|---|---|---|
| 0. Kickoff | confirm scope, people ([RACI](09-raci.md)), channels | `[ ]` | Delivery lead | RACI agreed |
| 1. Discovery | [questionnaire](01-discovery-questionnaire.md), two sample files | `[ ]` | Analyst | questionnaire complete; unknowns owned |
| 2. Design | [solution design](02-solution-design.md), choices in its table | `[ ]` | Solution architect | design agreed by client IT |
| 3. Environment | tenant, users and roles, keys, delivery path (upload / SFTP / S3), notifications | `[ ]` | Platform engineer | test file ingested and masked |
| 4. Mapping and rules | [mapping spec](03-data-mapping-spec-template.md), client rules, approvals | `[ ]` | Analyst | spec signed; rules approved by someone other than their author |
| 5. Data fixing loop | run rules, issue letters, resubmissions, comparison | `[ ]` per round | Analyst + client | a file with no blocker failures |
| 6. UAT | [UAT plan](05-uat-plan.md) | `[ ]` | Manager + client | all scripts pass, defects triaged |
| 7. Go-live decision | [checklist](06-go-live-checklist.md), manager sign-off | `[ ]` | Manager | sign-off recorded (mapping v1 created) |
| 8. Hypercare | [hypercare plan](08-hypercare-plan.md), recurring checks, auto-accept decision | `[ ]` | Support lead | exit criteria met |

## Milestones and the product statuses they correspond to

| Milestone | File status |
|---|---|
| First file received and checked | `received` then `masked` |
| Mapping approved | `mapped` then `under_review` |
| Rules run | `rules_run` |
| Client to fix something | `issues_sent` (letter approved by a manager) |
| Ready for decision | `ready_for_signoff` (zero blocker failures) |
| Live | `live`; later files are recurring and end `accepted` |

## Risks to carry (examples; replace with this client's)

| Risk | Likelihood | Impact | Mitigation | Owner |
|---|---|---|---|---|
| Real PHI appears in a file | `[ ]` | high | stop; this product is for synthetic data until the production workstreams exist | Delivery lead |
| Client changes layout without notice | `[ ]` | medium | schema checks raise an exception with the reason | Analyst |
| Free-tier model unavailable | `[ ]` | low | mapping falls back to heuristics and retrieval; see runbook | Platform engineer |
| Same person maps and signs off | `[ ]` | medium | enforced by the product; staff two managers | Delivery lead |

## Assumptions

`[Fill in: sample volume, client availability, number of fix rounds, who provides credentials.]`
