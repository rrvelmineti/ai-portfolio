# 9. RACI

**R**esponsible (does it) · **A**ccountable (one person, decides and answers for it) · **C**onsulted
before · **I**nformed after. Roles map to product roles in brackets. Names are for the delivery team to fill
in; the product enforces the starred rules whatever this table says.

| Activity | Delivery lead | Analyst *(analyst)* | Manager *(manager)* | Platform engineer *(admin)* | Client data owner | Client IT | Security owner |
|---|---|---|---|---|---|---|---|
| Scope and plan | A | C | C | C | C | I | C |
| Discovery questionnaire | A | R | I | C | R | C | C |
| Solution design | A | C | C | R | C | R | C |
| Environment, users, keys | C | I | I | A / R | I | R | C |
| Delivery path (SFTP / S3) credentials | I | I | I | R | I | A / R | C |
| Mapping spec content | C | R | A | I | C (signs it) | C | I |
| Approving mappings *(analyst)* | I | A / R | I | I | C | I | I |
| Client-specific rules | I | R | C | I | A (what is right) | I | I |
| Approving a rule *(not its author)* ★ | I | A / R | I | I | C | I | I |
| Issue letter drafted | I | R | I | I | I | I | I |
| Issue letter approved *(not its author)* ★ | I | I | A / R | I | I | I | I |
| Client fixes data and resubmits | I | C | I | I | A / R | C | I |
| UAT execution | I | R | A | C | R | C | C |
| Go-live sign-off *(never someone who approved its mappings)* ★ | C | I | A / R | I | C | I | C |
| Turning on auto-accept for a tenant | C | C | A | R (config) | C | I | C |
| Accepting a recurring exception *(not an approver of its mappings)* ★ | I | C | A / R | I | I | I | I |
| Day-to-day exceptions and digest | I | R | A | I | I | I | I |
| Incident: unmasked personal data | C | R | C | R | I | I | A / R |
| Secrets and key rotation | I | I | I | A / R | I | R | C |
| Hypercare exit | A | R | R | C | C | I | I |

★ **Enforced by the product** (four-eyes), not only by policy: the sign-off, the letter approval, the
rule approval and the exception acceptance each refuse the person who authored or approved the thing
they would be deciding. Put different people in those roles.

Rules of thumb: one accountable person per row; at least two people hold the manager role; the person who
maps is never the person who signs off.
