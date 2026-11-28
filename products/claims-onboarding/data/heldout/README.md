# Held-out synthetic claims (clients 11–13)

**Do not tune anything on these files.** They exist to measure Phase 5 column mapping, and
the Phase 4 PII classifier, on header styles that clients 1–10 never use. They were
generated and committed before any mapping code existed. A test pins the SHA-256 of this
manifest, so a changed file fails CI.

| Client | Plan (fictional) | Style | Format |
|---|---|---|---|
| 11 | Oakmont Benefits Administration | Mainframe all-caps hyphenated names (`CLM-ICN`, `SBSCR-ID`, `RNDR-PRV-NPI`) | Pipe-delimited `.txt`, `MM/DD/YYYY` |
| 12 | Mutuelle des Lilas | French headers (`N° Sinistre`, `Date des soins`, `Montant remboursé`) | UTF-8 with BOM `.csv`, `DD/MM/YYYY` |
| 13 | Tern Point Administrators | Terse abbreviations (`CLMNO`, `DOSFR`, `BLAMT`) | `.xlsx`, `MM-DD-YYYY` |

Each client has two weeks. As in clients 1–10, week 2 renames one header and adds one
column. Each file has three keys:

- `weekN.mapping.json`: the true target of every column;
- `weekN.errors.json`: the planted errors;
- `weekN.pii.json`: the true PII type of every column.

Every value is invented, and procedure codes are synthetic (Z + 4 digits).

```bash
uv run python -m claims_onboarding.synthetic generate-heldout   # rewrites this folder
uv run python -m claims_onboarding.synthetic check              # checks both data sets
```
