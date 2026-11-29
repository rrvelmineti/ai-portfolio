# ai-portfolio

Production-grade AI portfolio monorepo: one shared platform and four products
(claims-onboarding, query-desk, rewards-advisor, meal-vision).

- Working rules and stack: [`CLAUDE.md`](CLAUDE.md)
- Phase plan and status: [`docs/plan.md`](docs/plan.md)
- Changes: [`docs/CHANGELOG.md`](docs/CHANGELOG.md)
- Architecture: [`docs/architecture.md`](docs/architecture.md)

## Live demo

**Claims onboarding demo: https://claims-onboarding-demo.onrender.com/ui**

- **Host:** Render's free plan, in the **light** profile. Local models are replaced by API
  calls, and some guardrail numbers are lower than the full profile's:
  [docs/deploy-profiles.md](docs/deploy-profiles.md). Setup and trade-offs: ADR 0008 and
  [docs/deploy-render.md](docs/deploy-render.md).
- **First visit:** it sleeps when idle, so the first visit after 15 minutes takes about a
  minute to wake.
- **Sign-in:** the sign-in card lists the guest logins.
- **Click path:** [docs/demo-walkthrough.md](docs/demo-walkthrough.md). The final go-live
  sign-off needs the private manager login.
- **Data:** synthetic only, reset every night.

The platform demo (AI questions with PII masking and injection blocking) isn't hosted; run
it locally:

```bash
docker compose --profile demo up --build   # then open http://127.0.0.1:8080/
```

- **Guest logins** (tenant `demo`): `demo-viewer`, `demo-analyst` and `demo-reviewer`.
  Their passwords are shown on the demo's landing page. The admin account is not public.
- **Try:** ask the AI a question containing a (synthetic) name or email and see it masked
  before the model sees it; try a prompt injection and see it blocked; request a refund
  as one guest and approve it as another.
- **Limits:** 15 AI calls per guest a day, 60 a day for everyone and 1,500 a month. After
  that you'll see "Demo limit reached" and when it resets.
- **First AI call:** it takes a few seconds more while the guardrail models load.

**Claims onboarding walkthrough, locally (full profile, one command):** `bash scripts/demo_up.sh` (or
`scripts\demo_up.ps1` on Windows) opens http://127.0.0.1:8081/ui with a ready-made story.
Click path and logins: [docs/demo-walkthrough.md](docs/demo-walkthrough.md).

## Quick start

```bash
uv sync
uv run pre-commit install
uv run pytest
```

All data in this repository is synthetic. Secrets are supplied via environment
variables only — see `.env.example`.
