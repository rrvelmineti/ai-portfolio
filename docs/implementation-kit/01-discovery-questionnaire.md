# 1. Discovery questionnaire

Complete with the client's data owner and IT contact in one session (`[60-90 min]`). Answers feed
the [data mapping spec](03-data-mapping-spec-template.md) and the [solution design](02-solution-design.md).
Mark each answer *known*, *to confirm* or *unknown*; unknowns become plan risks.

## A. The feed

1. What system produces the claims extract, and who owns it?
2. File format: CSV, pipe- or tab-delimited, Excel (.xlsx), fixed width, EDI? (The product reads
   delimited text and .xlsx; anything else needs a conversion step outside it.)
3. Encoding (UTF-8, UTF-8 with BOM, Latin-1?), header row position, title lines above it, a footer or
   TOTAL row?
4. Rows per file and file size in a normal week and the largest ever seen. (The intake limit is
   configurable; confirm it fits.)
5. How often, on what day, by what time? What does a late or missing file look like to the client?
6. Is each file the full history or only the new period? Can a claim appear in two files?
7. Do you send **one** extract or several (for example medical and pharmacy)? *The product treats each
   client code as one feed; a second extract needs a second client code.*
8. Can the client send a sample of **at least two** consecutive files? Recurring checks need a baseline of
   two accepted files before anything can be accepted by the system.

## B. Delivery

9. How will files reach us: manual upload, an SFTP drop (host, port, host key, path) or an S3-compatible
   bucket? Who creates the credentials and who rotates them?
10. Which network paths are allowed? (The product refuses private and internal addresses for sources;
    `ALLOWED_SOURCE_HOSTS` is the allow-list for the exceptions.)
11. Are files encrypted in transit and at rest on the client's side? Any PGP wrapper?

## C. Data

12. For each column: heading, example of the **format** (not a real value), and which field of the
    [claims dictionary](03-data-mapping-spec-template.md) it should map to.
13. Date format(s) (`MM/DD/YYYY`, `DD/MM/YYYY`, `YYYY-MM-DD`...) and amount style (`$1,234.50`, `1234.50`,
    `1.234,50`). Day-first versus month-first cannot be told apart from the data when separators match: ask.
14. Columns that are identifiers or personal data beyond the dictionary (names, addresses, phone, SSN)?
    *Masking is default-deny, but tell us which exist so the privacy report can be checked against them.*
15. Free-text columns (notes, adjustment reasons)? Who may see them?
16. Known quirks: duplicated claim numbers, reversals (negative amounts), adjusted claims, test rows.
17. Rules the client already applies to this data. Which failures must block the file, and which only warn?

## D. People and process

18. Who at the client fixes data problems, and in what time? Who receives the issue letter?
19. Who at our side maps (analyst) and who signs off go-live (manager)? Different people are required.
20. Notification preferences: Slack channel, email, a webhook for their systems, CRM stage updates.
21. Go-live definition: how many clean files in a row, and who at the client agrees?
22. Is auto-acceptance of a clean recurring file acceptable to the client **and** to your own
    compliance function? (It is off by default per tenant: `RECURRING_AUTO_ACCEPT_TENANTS`.)

## E. Risk and compliance

23. Data classification and whether real PHI will ever enter this system. *If yes, stop: this
    product is built and tested on synthetic data only; see the case study's "what production would add".*
24. Retention of raw files and parsed rows; deletion requests.
25. Which model providers are acceptable, and are paid, no-training terms required?
26. Audit and evidence requests: who asks, how often, in what form?

## Output of discovery

- Completed questionnaire with each unknown assigned an owner and a date.
- A first draft of the mapping spec for the headings you have seen.
- Go / no-go on proceeding, recorded in the [project plan](04-project-plan-template.md).
