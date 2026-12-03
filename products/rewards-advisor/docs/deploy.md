# Deploying Rewards Advisor to Render (free) + Neon (free)

A one-time setup by the owner, after the Step 2 PR is merged. Nothing here needs a card; if a
screen asks for one, stop. **None of this touches the Claims service, its Neon project, its
secrets or its variables.** Design: [ADR 0029](../../../docs/decisions/0029-rewards-isolation.md).

## 1. Neon: a second, separate project

1. In Neon, create a **new project** (not a branch of the Claims project). Name it
   `rewards-advisor-demo`; region AWS `us-east-1`. Keep the default database and owner role.
2. From **Connect**, with **Connection pooling off** (the direct host), copy:
   - **Owner URL** (`...neondb_owner:...@ep-xxx.us-east-1.aws.neon.tech/neondb?sslmode=require`):
     for GitHub only.
   - **App URL**: the same host and database with the user `rewards_app` and a new password you
     choose: `postgresql://rewards_app:<REWARDS_APP_DB_PASSWORD>@ep-xxx.../neondb?sslmode=require`.
     This one goes into Render. The deploy workflow creates the role with that password.

## 2. GitHub: Rewards-only secrets and variables

Repository, Settings, Secrets and variables, Actions. Add (nothing existing is edited):

| Kind | Name | Value |
|---|---|---|
| Secret | `REWARDS_NEON_OWNER_DATABASE_URL` | the Rewards **owner** URL |
| Secret | `REWARDS_APP_DB_PASSWORD` | the password you chose for `rewards_app` |
| Variable | `REWARDS_DEMO_BASE_URL` | `https://rewards-advisor-demo.onrender.com` (adjust if Render gave another name) |
| Variable | `REWARDS_DEPLOY_ENABLED` | set to `true` last, in step 4 |

## 3. Render: a second Blueprint with its own path

Render has supported custom Blueprint paths since 2026-02-09
([changelog](https://render.com/changelog/blueprints-now-support-custom-filenames-and-paths)).

1. Dashboard, **New > Blueprint**, connect this repository.
2. Name it `rewards-advisor`, branch `main`, and set **Blueprint Path** to
   `products/rewards-advisor/render.yaml`. Leave the existing Claims Blueprint alone.
3. Render shows one service, `rewards-advisor-demo`, free plan. Enter `REWARDS_DATABASE_URL`
   (the **App URL** from step 1) when asked. Apply.
4. The service builds from the `deploy-rewards` branch, which does not exist until the first
   deploy; the first build fails or waits. That is expected.

If the Blueprint Path field is missing in your dashboard, create a **New > Web Service** by hand:
Docker, this repository, branch `deploy-rewards`, **Dockerfile Path**
`./products/rewards-advisor/Dockerfile`, **Docker Build Context Directory** `.`, free instance,
region Virginia, **Health Check Path** `/healthz`, environment `REWARDS_APP_ENV=demo` and
`REWARDS_DATABASE_URL` as above.

## 4. First deploy

1. Run the **Rewards deploy** workflow once with *dry run* ticked: it prints whether a push would
   deploy and deploys nothing.
2. Set the variable `REWARDS_DEPLOY_ENABLED` to `true`, then run **Rewards deploy** manually
   (a manual run always deploys). It migrates the Rewards database, creates `rewards_app`, moves
   `deploy-rewards`, waits for Render's build and checks `/healthz` and `/readyz`; on failure it
   moves the branch back.
3. From then on, a green CI run on `main` redeploys Rewards only when the Rewards path list matches
   (`products/rewards-advisor/paths.txt`; `core/**` always).

## Free-tier limits (checked 2026-12-02; see docs/plan.md "Before product 2")

Render's 750 free instance hours a month are shared by every free service in the workspace, and a
service sleeps after 15 minutes idle (about a minute to wake). Neon's free plan allows several
projects, each with its own compute hours and 1 GB of storage.
