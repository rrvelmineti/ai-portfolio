# 0028 · Path-gated CI and deploy

Status: accepted

## Context

One workflow set serves one product. CI ran every job on every change, and `deploy.yml` redeployed,
migrated and reseeded the live demo after any green push to `main`, including a docs-only merge. The UI
walk followed every successful Deploy run. With a second product that would mean its merges redeploying
and reseeding claims, and claims failures blocking its PRs.

## Decisions

1. **One list of paths** in `.github/claims-paths.txt`, read by `scripts/path_gate.py` (standard library,
   fails open: an unknown base means "changed"). Lists: `deploy` (what the demo is built from and the
   scripts the deploy runs), `ci` (deploy plus the root files the claims tests read), `infra`.
   `core/**` is in all of the claims lists: core is shared, so a core change always tests and redeploys
   claims.
2. **CI** has an always-on `lint` job (ruff, format check, mypy; moved out of the full matrix leg). The
   claims test matrix, Firefox/WebKit and the image build run only when the `ci` list matches; Terraform
   only for `infra/**`. A `changes` job and job-level `if` are used instead of workflow-level `paths:`,
   because skipped jobs satisfy required checks and a path-filtered workflow leaves them pending.
3. **The base is the last deployed commit** (the `deploy` branch head), not the push's parent. Otherwise a
   claims change that failed CI, followed by a docs-only commit, would pass with the claims tests skipped and
   then deploy the untested code. PRs compare from the merge base. No deploy branch yet: everything runs.
4. **`deploy.yml`** deploys only when the `deploy` list matches; a manual run always deploys, and a `dry_run`
   input prints the decision and deploys nothing.
5. **`ui-walk.yml`** requires the triggering run's `deploy` job to have succeeded (read through the jobs
   API). A Deploy run whose gate said "nothing to deploy" also ends green, and must not walk or reseed the
   live demo. Manual runs always walk.

(ADR 0034 refines item 1: `uv.lock` and `pyproject.toml` now count for a deploy only when the image's
resolved requirements change.)

## Consequences

- Docs-only and other-product merges no longer touch the live demo; a docs PR runs `lint` and `changes`
  only. History check over the last merges: #56 to #59 (docs and integration scripts) would not have
  redeployed; every product or core change would have.
- A file copied into the image from outside the product and core must be added to the `deploy` list. A test
  reads the Dockerfile and fails if one is missing.
- Required checks: the new `lint` check should be marked required in branch protection (the matrix legs no
  longer lint). Their names are unchanged and count as passing when skipped.
- Not changed yet (staged, `docs/plan.md` "Before product 2"): files and workflows are not moved or renamed,
  and the concurrency group and variables are still shared. Another product with code needs its own lists.

## Evidence (2026-12-02)

- Dry run of Deploy demo on the branch (run 46898826151): `deploy: changed=true (9 files changed since the
  last deployed commit; 6 on the list)`, the `deploy` job skipped by `dry_run`.
- Merging the change itself redeployed once, as it changes the deploy chain: Deploy demo run 46902122287
  (`changes` and `deploy` succeeded), then UI walk run 46902692491 (`deployed` found the successful deploy
  job and the walk passed).
- This note was merged as a docs-only change: CI ran `lint` and `changes` only, and Deploy demo's `deploy`
  job was skipped, so neither a deploy nor a UI walk touched the live demo (see the run list for the commit
  that added it).
