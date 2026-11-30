# Local walkthrough: claims onboarding in 3 minutes

A ready-made story you can record from your laptop. Everything is synthetic.

## Start it

You need Docker (Desktop on macOS/Windows, or Engine with Compose v2 on Linux).

```bash
bash scripts/demo_up.sh
```

On Windows (PowerShell):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\demo_up.ps1
```

The script:
1. creates `.env` from `.env.example` if it's missing and generates any missing secret
   (database passwords, `JWT_SECRET`, the `DEMO_*_PASSWORD`s, `CLAIMS_FILE_KEYS`,
   `CLAIMS_HASH_KEYS`). Values are written to `.env` and never printed;
2. reads `GEMINI_API_KEY` / `GROQ_API_KEY` from your `.env` (put them there first; without
   them AI suggestions fall back to the non-AI signals);
3. runs `docker compose --profile demo up -d --build`: Postgres, a one-shot `migrate` job
   (migrations, demo users, the story below) and the claims app;
4. waits for the app and opens **http://127.0.0.1:8081/ui**.

The first build downloads the models and takes a few minutes; later starts take seconds.

To start over with a fresh story (wipes the database and stored files, keeps `.env`):

```bash
bash scripts/demo_reset.sh
```

```powershell
powershell -ExecutionPolicy Bypass -File scripts\demo_reset.ps1
```

## Logins

Tenant `demo`; type the user as `demo/<user>`. Passwords are the matching
`DEMO_*_PASSWORD` values in your `.env`.

| User | Role | Use it for |
|---|---|---|
| `demo-analyst` | analyst | the main path: mapping, rules; approved every seeded mapping |
| `demo-reviewer` | analyst | the second person: approves or rejects the analyst's rule drafts |
| `demo-manager` | manager | go-live sign-off, letter approval, accepting exceptions (a guest on the hosted demo) |
| `demo-admin` | admin | everything, plus users, sources and subscribers; private |
| `demo-viewer` | viewer | read-only |

Sign-off is **manager-only**, so neither demo-analyst nor demo-reviewer can sign off; use
demo-manager (or demo-admin). Four-eyes also stops anyone who approved a file's mappings from signing it off,
which is why the seeded mappings were approved by demo-analyst, not demo-admin.

## The story that's already there

| Client | File | Status | Why it's there |
|---|---|---|---|
| **MDL** Mutuelle des Lilas (12, held out) | `week1.csv`, French headers | Masked | ready for AI mapping on camera |
| **CVH** Cedar Valley Health (2) | `week1.txt` | Issues sent | mapped, rules run, 8 blocker rules failed; its issue letter was drafted by demo-analyst and approved by demo-admin |
| **HHP** Harborview Health Plan (5) | `week1-corrected.csv` (planted errors removed) | Ready for sign-off | clean; mappings approved by demo-analyst |

Plus **one pending AI rule suggestion**, `paid_date not after service_date`. It's
backwards, would flag 797 of client 2's 800 rows, and is marked **"Suspicious: review
carefully"**.

## Click path (about 3 minutes)

| # | Screen | Login | What to do and say |
|---|---|---|---|
| 1 | **Home** `/ui` | demo-analyst | Sign in. The six steps, and the headline results from the committed evaluation: **0 wrong-confident suggestions** first, then mapping accuracy (synthetic held-out clients) 100%, rules 681/681, 0 PII columns unmasked. Synthetic data; the results docs give method and caveats. |
| 2 | **Clients** | demo-analyst | Three files at three stages. Click **Privacy report →** on MDL (or go through Intake first). |
| 3 | **Intake** | demo-analyst | Pick MDL: detected format, header line, 600 rows, columns in French. **Next: privacy report →** |
| 4 | **Privacy report** | demo-analyst | 9 of 16 columns masked; unclassified columns are masked by default; codes and amounts kept. **Next: map columns →** |
| 5 | **Mapping** | demo-analyst | Model **Gemini 3.5 Flash-Lite**, press **Suggest mappings** (about 5 s). French headers mapped with confidence and reasons; one column abstains ("Unsure") instead of guessing. Optionally tick a few and **Save decisions**. |
| 6 | **Rules** | demo-analyst | Pick CVH (selected by default): 8 blocker rules failed with masked examples, so the file went back to the client. Under **Waiting for approval**, the AI draft is suspicious; **Approve** is disabled for its author. |
| 7 | **Rules** | demo-reviewer | **Switch user** → demo-reviewer. Type a reason ("backwards: paid comes after service") and **Reject**. |
| 8 | **Sign-off** | demo-analyst | **Switch user** → demo-analyst. HHP is ready, no blocker failures, mappings approved by demo-analyst. **Approve go-live** → *Refused: only a manager can sign off.* |
| 9 | **Sign-off** | demo-admin | **Switch user** → demo-admin. **Approve go-live** → the file and its client are **Live**. |

**Optional: a file that arrives by itself (local demo only).** Client **NWH** has a watch
folder: an SFTP server in the compose network with one synthetic file waiting. On
**Intake**, the **Watch folders** card shows the source and its last poll. Press **Poll
now**: the file is pulled through the same intake (it appears in the file list as NWH
`week1.csv`; its report shows an **SFTP** badge) and moves to `processed/` on the server.
Pressing it again finds nothing new. The hosted demo has no SFTP server or poller.

**Optional: the letter the client got.** On **Rules**, pick CVH: under the results, the **Issue
letter** card shows what was sent: a plain-English opening, then one row per failing rule
with the client's own column heading, how many rows, up to three example row numbers and how
to fix it. No claim values. Download it as HTML or PDF. In a new file's case (a corrected
resubmission), a **Compared with file 1** card says what was fixed, is still open or is new.
Drafting and editing a letter is for demo-analyst; approving it is for a manager who wrote
none of it (a letter can't be approved by its author). Notifications (Slack, signed
webhooks, the GitHub follow-up) are off in the demo unless you set them in `.env`.

**Optional: ask the assistant.** On **Clients**, **Ask about onboarding** answers in plain words
from the facts on the other screens: try *What's blocking CVH?*, *Which clients are ready for
sign-off?*, *Who has letters awaiting approval?* or *Which clients have watch-folder errors?*.
Each line says which numbered facts it rests on (open **Facts used**) and links to the screen
that fixes it. A request to change something (*Approve the letter for CVH*), a question about
other organisations, or anything off-topic is refused with a pointer to the right screen. It
is read-only and works for every role including the viewer. If the model is unavailable the
answer is built from the facts alone and says so.

**Optional: the next weekly file (recurring feeds).** Once HHP is live (step 9), HHP's next file is
*recurring*: its approved mapping is carried with no model call, and only what changed reaches a
person. On **Intake** upload `data/recurring/client_05_hhp/week3.csv`. HHP went live on its week-1
layout and this file has the later layout, so **Exceptions** shows the file with **11 of 16 columns
carried** and three changed (two renamed, one new); the mapping model is asked about those three
columns only. An analyst approves the suggestions on **Mapping** and runs the rules, then a manager
(who approved none of the mappings) accepts it on **Exceptions** with a note. A file with nothing
changed would be accepted by the system, if the client has two accepted files to compare with, and
shows under **Recently auto-accepted**; with fewer it waits as *no baseline yet*. Counts and headings
only, never a value.

Screenshots of each step from an end-to-end run: [`docs/demo-screenshots/`](demo-screenshots/).

To record again, run `scripts/demo_reset.sh` (or `.ps1`) first.

## On the hosted demo (Render)

- **Profile:** the same story runs in the **light** profile. The home footnote says so and
  links to `/ui/profiles`.
- **Sign-in:** the card lists the guest logins.
- **Sign-off:** use the public guest **`demo-manager`** for step 9 (it can sign off, approve
  letters and accept exceptions; it can't manage users, sources or subscribers: ADR 0021).
  `demo-admin` stays private.
- **Recurring story:** Bluewater Benefits has a clean file the system accepted and an exception
  waiting; the *Sample files* card on Intake has files for the other steps. The three-minute
  script is [demo-script.md](demo-script.md).
- **Reset:** the story is rebuilt every night.

## Notes

- AI calls use your own free-tier keys. Free tiers may use inputs for training; the model
  only ever sees headers and masked samples (ADR 0013).
- Ports: the claims app is on 127.0.0.1:8081 and the platform demo on 127.0.0.1:8080;
  Postgres on 127.0.0.1:5432. Everything binds to localhost only.
- If something fails: `docker compose --profile demo logs migrate claims`.
