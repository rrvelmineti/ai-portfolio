# 0033 · The UI walk gets a tenant of its own

Status: accepted

## Context

The post-deploy browser walk (`ui-walk.yml`, ADR 0022) clicked the visitor story on the live demo as
dedicated smoke users, but inside the public `demo` tenant, on the same clients the guests use. Issue
#66: a walk failed at its last step because the Bluewater exception card, which the story expects
masked and waiting, was already "Under review". The same code had passed that morning and passed again
on a rerun, so it was not a product regression. A person (or a second walk) working on the shared demo
at the same time is the likeliest cause; the logs cannot prove it. Either way the design allowed it: a
visitor could change the very client the walk was about to click, and the walk's last step reset and
reseeded the public demo, wiping whatever visitors had done.

## Decisions

1. **A separate tenant, `walk`.** Tenants are the platform's isolation boundary (every claims table has
   `tenant_id`, with composite foreign keys). Guests sign in as `demo/...`; a login names its tenant, so
   they cannot see or change anything in `walk`. A client-level hide would need an access rule the
   platform does not have.
2. **Same scripts, one switch.** `DEMO_TENANT_SLUG` (default `demo`, validated as a slug) points the
   seed, the story, the smoke users and the reset at another tenant. Only the walk job sets it, for the
   whole job; the deployed app never reads it. Claims' own `DEMO_TENANT` now comes from core, so there is
   one definition.
3. **Each run builds the tenant, walks it and cleans it.** With fresh random passwords nobody keeps (the
   story's own users, `demo-admin`/`demo-analyst`/`demo-reviewer`, exist in `walk` only because the story
   needs actors; the public guest passwords are never used there), it runs `seed_demo.py`,
   `smoke_users.py` and `seed_walkthrough.py --reset`, walks as `walk/smoke-analyst` and
   `walk/smoke-manager`, and always ends with `reset_demo.py`, which clears the tenant's claims data and
   deletes the smoke users.
4. **The walk never touches the public demo.** It no longer resets or reseeds the `demo` tenant at the
   end, so a visitor's session is not wiped by CI. The deploy still seeds `demo` once; the nightly reset
   still runs; both are unchanged.
5. **Tested.** Two real tenants at the API: the walk's user sees the seven story files and the waiting
   exception; a guest sees no files, clients or exceptions and gets 404 trying to read, suggest on or run
   rules on a walk file, which stays masked. The workflow is checked statically: the job-wide
   `DEMO_TENANT_SLUG`, `walk/...` logins, no public guest secret, one cleanup step with `if: always()`, and
   exactly one `reset_demo.py` and one `seed_walkthrough.py`.

## Consequences

- #66's cause is not proven, only the shared state that allowed it is removed. A walk can still fail for
  other reasons: the suggestion step calls a live model, whose answer decides whether a column settles by
  itself. Such a failure now leaves the public demo as it was.
- The live app's `RECURRING_AUTO_ACCEPT_TENANTS` names `demo`. The walk story is built by the CI job,
  which sets it for the build, so a clean recurring file is auto-accepted in the seed; a walk step that
  uploaded a clean recurring file live would not be auto-accepted in `walk`. The walk has no such step
  (checked by running the new walk on this branch before merging).
- The `walk` tenant persists, empty (plus the base dictionary and clients the reset restores), between
  runs. Its audit rows are pruned by the same 7-day retention.
- Changing the flaky HubSpot test (`test_only_the_named_tenant_syncs...`) rides in the same change: it
  asserted that the bare string `222` was absent from every request body, and bodies hold random tenant
  slugs. It now compares the `claims_row_count` field's values, and also requires that A's count was sent.
