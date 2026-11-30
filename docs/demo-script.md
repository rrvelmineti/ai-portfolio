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
4. Pre-load nothing else. Stay under the caps (15 AI calls per guest a day): this script uses one.

## Script

| Time | Screen and exact clicks | Say |
|---|---|---|
| **0:00–0:15** | Home `/ui`, signed out, then sign in as `demo-analyst` | "A health plan client sends a claims extract. Getting it mapped, checked and signed off is slow, repetitive work. This product does the routine part and puts a person only where judgement is needed. Everything here is synthetic data." |
| **0:15–0:35** | Home: point at the results strip | "These numbers aren't typed in. They're read from committed results documents. Mapping accuracy on held-out clients: <!--r:mapping_accuracy-->100%<!--/r-->, with <!--r:mapping_wrong_confident-->0<!--/r--> wrong-and-confident suggestions. Planted data errors found by the rules: <!--r:rules_agreement-->681 of 681<!--/r-->. Personal-data columns left unmasked: <!--r:pii_columns_unmasked-->0 of 208<!--/r-->." |
| **0:35–1:00** | **Clients** → click **Privacy report →** on **MDL** (Mutuelle des Lilas) | "A new client's first file, French headings. Before any model sees it, the file is masked. This report shows each column's type and how many cells were masked: counts and headings, never values. Masking is default-deny: a column stays visible only if it's known to be safe." |
| **1:00–1:25** | **Mapping** → model **Gemini 3.5 Flash-Lite** → **Suggest mappings** (about 5 s) | "The model sees headings and masked samples only. Each French column gets a target with a confidence and a reason. This one says *Unsure* instead of guessing: abstaining is a result, not a failure. An analyst approves; approvals teach the next client." |
| **1:25–1:50** | **Rules** → pick **CVH** (Cedar Valley Health) → scroll to **Issue letter** | "Rules run in code on every row. Cedar Valley's file failed eight blocker rules, so it went back to the client as a letter: one line per failure, their own column heading, how many rows, how to fix it. No claim values. The letter's author can't approve it; a manager does." |
| **1:50–2:15** | **Sign-off** → **Harborview (HHP)** → **Approve go-live** as analyst (refused) → **Switch user** → `demo-manager` → **Approve go-live** | "Harborview is clean and ready. The analyst approved its mappings, so the analyst can't sign it off, and sign-off is for managers anyway: refused. The manager, who approved nothing, signs off. The file is Live and the client's mapping is fixed as version one." |
| **2:15–2:40** | **Exceptions** (any login) | "Every weekly file after go-live is checked against that mapping. Bluewater's clean file was accepted by the system with no person, and it's listed here so nothing passes unseen. This one added a column: only that column is sent to a model, and a person approves it. Auto-accept is off by default and a tenant must turn it on. Planted changes detected in the evaluation: <!--r:recurring_detected-->24 of 24<!--/r-->, with <!--r:recurring_false_accepts-->0<!--/r--> changed files wrongly accepted." |
| **2:40–3:00** | **Metrics** → scroll from *Live* to *Evaluation* | "Live counts on top, counted from the database now. Below, each evaluation result with a link to the document it came from. Estimated AI cost at paid rates is about <!--r:est_cost_per_file-->$0.0021<!--/r--> a file; that is an estimate, the demo runs on free tiers. The limits are in the case study: synthetic data, small held-out sets, and the same author wrote the data and the detectors. Thanks for watching." |

## If something goes wrong on camera

- **Mapping returns "limit reached":** the demo's AI caps are doing their job. Stop, wait for the reset
  or use a different guest, and re-take; don't raise a cap to finish a video.
- **A sleeping host:** the first request is slow. Cut it; start the take from a loaded screen.
- **A step shows different data:** someone used the demo. Re-run *Demo reset* and start again.

## After recording

Put the link in the README's "Demo video" line, and tell the case study's reader the video date.
The script is the only place the voice-over lives; update it if the screens change.
