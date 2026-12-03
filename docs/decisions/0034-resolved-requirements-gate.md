# 0034 · Dependency files count only when the image's resolved requirements change

Status: accepted

## Context

ADR 0028 gated CI and deploys by path. `uv.lock` and the root `pyproject.toml` stayed on every product's
deploy list because they decide what the image installs, but they are shared: Rewards adding SciPy
(phase 1b) changed both files and so would redeploy and reseed the live Claims demo, although the Claims
image installs exactly what it did before. A path match cannot tell the difference.

## Decisions

1. **Compare what the image installs.** A paths-file line
   `requirements:<package>[+group...]=<file>,<file>` makes the named files count only when the
   *resolved requirements* of that package's install closure differ between the two commits. The closure
   is read from `uv.lock` at both: the third-party packages (name, version, source, hashes) reachable from
   the package and the named dependency groups. Workspace members are walked for their dependencies but
   not listed, because their source is already covered by the path patterns (`core/**`, the product).
2. **Claims:** `ai-portfolio` with `nlp-models`, `nlp-models-light` and `serve`, the groups the image
   builds with (light, full, server). **Rewards:** `rewards-advisor`. The `dev` group is in neither image.
3. **Pure standard library.** The gate runs before anything is installed, so it parses the lockfile with
   `tomllib` and reads each commit's copy with `git show`; no `uv` is needed.
4. **It fails open.** A lockfile that is missing at either commit, unreadable, or lacks the package
   counts as changed, so a broken file can only cause an extra deploy, never a skipped one.
5. **CI still reads the files whole.** The `ci` lists name `uv.lock` and `pyproject.toml` as plain paths:
   the tests read pytest, coverage, ruff and mypy settings from `pyproject.toml`, so a tooling change must
   still run them. Only the *deploy* decision uses the resolved requirements.
6. **The reason is printed.** A decision says why, for example `+scipy==1.17.1` for Rewards, or
   `uv.lock, pyproject.toml changed but the resolved requirements of ai-portfolio are unchanged`.

## Consequences

- Phase 1b (SciPy, a Rewards dependency) would have skipped the Claims deploy. On the real lockfile the
  Claims closure is 121 packages before and after that change, while Rewards' grew by `numpy` and `scipy`.
- A change to a package Claims installs (a version bump, a new dependency of `claims-onboarding`, a pin in
  the `serve` group) still redeploys Claims; a package both products install redeploys both.
- Still redeploying Claims for Rewards-only work: `.github/workflows/ci.yml`, because it sits on the deploy
  list as part of the deploy chain. Splitting the Rewards job out of `ci.yml` would end that; not done here.
- Adding a product means adding its own `requirements:` line to its list.
- Tests (`core/demo/tests/test_path_gate_requirements.py`): a Rewards-only dependency skips the Claims
  deploy and triggers Rewards; a Claims-only package does the opposite; a shared one triggers both; the
  `serve` group counts and the `dev` group does not; a `pyproject.toml`-only change deploys neither product
  but still runs the tests; an unreadable or missing lockfile fails open; versions, extras and workspace
  members are read correctly; and the shipped lockfile gives each product its own closure.
