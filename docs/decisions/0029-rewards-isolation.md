# 0029 · Rewards Advisor is its own deploy unit

Status: accepted

## Context

Claims is live and owns the root: `Dockerfile`, `render.yaml`, the deploy chain, the
`demo-database` concurrency group, the Actions secrets and most of `scripts/`. A second product
must not redeploy, reseed, share a database with, or spend the secrets of the Claims demo, and the
Claims demo must stay exactly as it is (URL, secrets, data, nightly reset).

## Decisions

1. **Its own image.** `products/rewards-advisor/Dockerfile`, built from the repository root, copies
   `core/` and this product and nothing else; the Claims manifest is copied only because uv reads
   the workspace's member list. It installs with `uv sync --frozen --package rewards-advisor`, so
   the image holds `ai-platform-common`, `ai-platform-observability` and the product (about 157 MB
   of packages; no spaCy, no Presidio, no models). The root `Dockerfile` and `render.yaml` are not
   edited for this.
2. **Its own Render service** from a second Blueprint, `products/rewards-advisor/render.yaml`,
   created with Render's *Blueprint Path* setting (supported since 2026-02-09). Service
   `rewards-advisor-demo`, free plan, Virginia, branch `deploy-rewards`.
3. **Its own database.** A separate free Neon project, with its own owner role (in Actions
   secrets only) and its own app role `rewards_app`. No shared tables, no shared grants:
   `migrate_and_bootstrap.py` runs core's `migrate_all` and `bootstrap_app_role` with
   `REWARDS_GRANTS`, against that project only.
4. **`REWARDS_` settings.** Every product setting, secret and variable is prefixed. The product
   never reads a bare `DATABASE_URL`, and its deploy script never reads `OWNER_DATABASE_URL`,
   `APP_DB_PASSWORD`, `NEON_OWNER_DATABASE_URL` or `DEMO_*`, so a Claims value in the shell or the
   runner cannot reach the Rewards database by accident. The model providers' own variable names
   (`GEMINI_API_KEY`, `GROQ_API_KEY`) stay unprefixed because the shared gateway reads them; Rewards
   gets its own keys (and its own AI caps, in Phase 2).
5. **Its own deploy workflow.** `rewards-deploy.yml`: concurrency group `demo-database-rewards`,
   branch `deploy-rewards`, inert until `REWARDS_DEPLOY_ENABLED=true`, gated by
   `products/rewards-advisor/paths.txt` through `scripts/path_gate.py --paths-file`. `core/**` is on
   every product's list; neither product's list names the other.
6. **Its own CI job** (`rewards (tests and image)`) runs only when the Rewards list matches
   (core always), with its own coverage gate (80% of this package, `.coveragerc`) and image build.
7. **An import-boundary check** (`scripts/check_import_boundaries.py`): a product imports only
   `core` and itself, `core` imports no product, and neither may declare another product as a
   dependency. It is the first step of the always-on `lint` job and a pre-commit hook.
8. **Workspace membership without Claims impact.** `rewards-advisor` is a uv workspace member and is
   in the root `dev` group (for tests and mypy), not in the root project's `dependencies`. Both
   Claims image profiles skip the `dev` group, so the Claims image installs exactly what it did.

## Deferred (not done, on purpose)

`docs/plan.md` "Before product 2" items 1 and 3 for Claims: moving the Claims scripts and docs
into `products/claims-onboarding/`, and prefixing Claims workflows, variables, secrets and its
`demo-database` group. Each would touch the live Claims deploy chain for no Rewards benefit, and
the owner asked that the Claims URL, secrets, data and nightly reset stay as they are. Rewards uses
the prefixed names from the start, so the two stay apart without renaming Claims.

## Consequences

- Merging this changes `pyproject.toml`, `uv.lock`, `ci.yml` and `core/**` test files, all on the
  Claims deploy list, so the first merge redeploys and reseeds the Claims demo once, with the
  same image contents. It is held until the owner says the recording is done.
- A change under `products/rewards-advisor/` alone never matches a Claims list (a test checks this).
  A `core/**`, `pyproject.toml` or `uv.lock` change redeploys both products by design.
- Free-tier limits that remain shared (docs/plan.md "Before product 2" item 6): Render's 750 free
  instance hours a month are one pool for both services; each sleeps when idle and takes about a
  minute to wake. One GitHub Actions minutes pool.
- The Docker build is exercised by CI (`rewards` job); it was not built locally (no daemon).
