# Demo video script (3 minutes)

Target: **3:00**, one take of the screen with a voice-over. Record on the live demo at
https://claims-onboarding-demo.onrender.com/ui. Every figure said aloud comes from the
committed results; the values below are filled in by `scripts/render_results.py`, so re-read
this page, not your memory, before recording.

## Before you record

1. **Wake the host** and start from a clean story: run the *Demo reset* workflow (Actions, Run
   workflow), then open the site once and wait for the home screen. A sleeping free host takes
   about a minute.
2. Browser at 1280×720, zoom 100%, one window, no bookmarks bar. Two private windows help: one signed
   in as `demo-analyst`, one as `demo-manager` (use **Switch user** if you only have one).
3. Logins are on the sign-in card (tenant `demo`). The analyst and the manager are different guests on
   purpose: that is the four-eyes rule on camera.
4. Pre-load nothing else. Stay under the caps: a guest gets 15 AI calls a day and this script uses one (the strip on Mapping reads 15 of 15, then 14). A guest can also create only a few clients a day, and this script creates one.

## Script

On the hosted demo (the **light** profile) the Home tiles read as below. A local recording (full
profile) shows **3.1%** left for a person, and a different names tile; check the screen, not this page.

| Time | Screen and exact clicks | Say |
|---|---|---|
| **0:00–0:15** | Home `/ui`, signed out, then **Try it: sign in with a guest login** → `demo-analyst` | "A health plan client sends a claims extract. Getting it mapped, checked and signed off is slow, repetitive work. This product does the routine part and puts a person only where judgement is needed. Everything here is synthetic data." |
| **0:15–0:40** | Home: point at the results tiles, left to right | "These numbers aren't typed in. They're read from committed results documents. First tile: <!--r:mapping_wrong_confident-->0<!--/r--> wrong-and-confident suggestions. Mapping accuracy on the suggestions it makes is <!--r:mapping_accuracy-->100%<!--/r-->, with 1% left for a person; that is held-out synthetic clients. Planted data errors found by the rules: <!--r:rules_agreement-->681 of 681<!--/r-->. Personal-data columns left unmasked: <!--r:pii_columns_unmasked-->0 of 208<!--/r-->. And the weaker measure, in red on purpose: free-text names on an independent public set. The hosted demo's small model fully masks about 71% of names and falsely flags 25% of clean documents. That is why this is a demo on synthetic data, not a licence to load real data." |
| **0:40–1:00** | **Clients** → **Create a client**: Code `OKB`, Name `Oakmont Benefits Administration` → **Create client** | "A new client takes a short code and a name. Analysts and managers can do this; on the public demo a guest can create a few a day. It appears in the list below, and the confirmation links to its first upload." (Use a new code each take; the nightly reset removes them.) |
| **1:00–1:15** | Same screen: **All clients** → **Privacy report →** on **MDL** (Mutuelle des Lilas) | "A client's first file, French headings. Before any model sees it, the file is masked. The report shows each column's type and how many cells were masked: counts and headings, never values. Masking is default-deny." |
| **1:15–1:40** | **Mapping**. Point at the strip under the title: **AI calls left: 15 of 15**. Model **Gemini 3.5 Flash-Lite** → **Suggest mappings** (about 5 s); the strip drops to 14 | "Every screen that can use a model shows what's left of today's allowance before you press anything. The model sees headings and masked samples only. Each French column gets a target with a confidence and a reason. One says *Unsure*: abstaining is a result, not a failure. An analyst approves. When every column has a decision, the file moves to under review by itself; those moves are recorded as the system user, and approvals, letters and sign-off still need a person." |
| **1:40–2:00** | **Rules** → pick **CVH** (Cedar Valley Health) → scroll to **Issue letter** | "Rules run in code on every row. Cedar Valley's file failed eight blocker rules, so it went back to the client as a letter: one line per failure, their column heading, how many rows, how to fix it. No claim values. The letter's author can't approve it; a manager does." |
| **2:00–2:20** | **Sign-off** → **Harborview (HHP)** → **Approve go-live** as analyst (refused: only a manager can sign off) → **Switch user** → `demo-manager` → **Approve go-live** | "Harborview is clean and ready. The analyst approved its mappings, so the analyst can't sign it off: refused. The manager, who approved nothing, signs off. The file is Live." |
| **2:20–2:40** | **Exceptions** (any login) | "Every weekly file after go-live is checked against that mapping. Bluewater's clean file was accepted by the system with no person, and it's listed here so nothing passes unseen. This one added a column: only that column goes to a model, and a person approves it. Auto-accept is off by default. Planted changes detected: <!--r:recurring_detected-->24 of 24<!--/r-->, with <!--r:recurring_false_accepts-->0<!--/r--> changed files wrongly accepted." |
| **2:40–3:00** | **Metrics** → scroll from *Live* to *Evaluation* | "Live counts on top, counted from the database now. Below, each result links to its source document. Estimated AI cost at paid rates is about <!--r:est_cost_per_file-->$0.0021<!--/r--> a file; the demo itself runs on free tiers. The limits are in the case study: synthetic data, small held-out sets, and the same author wrote the data and the detectors. Thanks for watching." |

## If something goes wrong on camera

- **The strip says "No AI calls left" (or Suggest is disabled):** the demo's AI caps are doing their job; what needs no model still works. Stop, wait for the reset
  or use a different guest, and re-take; don't raise a cap to finish a video.
- **A sleeping host:** the first request is slow. Cut it; start the take from a loaded screen.
- **A step shows different data:** someone used the demo. Re-run *Demo reset* and start again.

## After recording

Put the link in the README's "Demo video" line, and tell the case study's reader the video date.
The script is the only place the voice-over lives; update it if the screens change.
