# 0032 · The wallet optimiser searches; the rules engine decides every number

Status: accepted

## Context

The old Streamlit app chose which cards to carry with a mixed-integer program (SciPy's HiGHS). Its
reward maths lived inside that program's constraints, which is the problem ADR 0030 removed: a second
place where a reward is computed can disagree with the first. Phase 1b ports the program onto the
engine so there is still one source of truth.

## Decisions

1. **The solver only searches.** It decides which cards to hold, how much of each line of spending goes
   to each earning segment of each card, and which category a choose-one rule is set to. Every number a
   user sees comes from replaying the chosen wallet through the engine (`annual_portions`).
2. **One eligibility function.** `engine.eligible_rules` decides which rules apply to a purchase; the
   engine earns with it, and `rules.segments.earning_segments` builds the optimiser's model from it. The
   optimiser cannot disagree with the engine about what applies.
3. **Agreement is tested, not assumed.** A property test runs random spending over random card sets and
   requires the solver's estimate and the engine's total to agree within $0.05; a result warns if they
   ever differ in production. The README's sample reproduces exactly ($454 baseline, then $483, $634,
   $737 and $761 for one to four cards).
4. **Even spending, stated everywhere.** Spending is assumed even across the year, so a monthly cap is
   scaled by 12 and a quarterly one by 4. That is exact only for even spending. The assumption is the
   first line of every API response and of `wallet-results.md`. Phase 4 replaces it with real monthly
   spend read from statements.
5. **What is left out, as in the engine:** rotating categories (a year plan needs a known calendar for
   every quarter), terms that could not be verified, sign-up bonuses, statement credits. Closed cards only
   count when the user says they hold them; a card whose base rate is unverified is excluded and listed.
6. **Deterministic ties.** Equal wallets are broken by a tiny per-card cost: fewer cards, then card id.
   The old README named Wells Fargo Active Cash as the flat 2% card; it ties with Citi Double Cash on that
   household, and the tie-break picks Citi Double Cash.
7. **The baseline** is one flat card: Citi Double Cash's base rate on all spending, read from its card
   file, as the old app's "flat 2%".
8. **SciPy is a runtime dependency, imported lazily.** `import scipy` happens inside the solve function,
   so the API starts and serves its other routes without it (a test checks this in a fresh process). It
   makes the installed environment about 169 MB larger on disk (328 MB against 159 MB). Memory is what
   the free 512 MB host limits: measured peak RSS is 110 MB at start and 172 MB after a wallet solve plus a
   five-point curve over all 25 cards. The image smoke test runs one optimisation and fails above 400 MB.
9. **The endpoint is bounded** because it is the one CPU-heavy route of a public demo: at most 40
   spending lines and 5 cards, a 15 second solver limit, two solves at a time, no database, no model call,
   no personal data.
10. **Hand-worked golden scenarios.** The README sample plus five new ones (a fee card skipped, a cap
    spilling to a second card, a choose-one category with a held closed card, a cap shared across
    categories, points against a large fee), each with its arithmetic in `eval/wallet_golden.jsonl`.

## Consequences

- Adding a card is still a JSON file; the wallet picks it up with no code change.
- The wallet is as good as the engine's terms: unverified terms are out, evidence levels are on the
  results pages, and the engine's flat-baseline and ranking behaviour are unchanged.
- Because the dependency is in the Rewards package, `uv.lock` and `pyproject.toml` change. Both are on
  Claims' deploy list, so the merge that adds SciPy redeploys Claims once, with the same image contents.
