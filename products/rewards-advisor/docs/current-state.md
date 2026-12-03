# Rewards Advisor: current state of the existing app

The source is [`rrvelmineti/card-rewards-optimizer`](https://github.com/rrvelmineti/card-rewards-optimizer)
(renamed on GitHub from the misspelled `credit-card-rewars-optimizer`; the old URL redirects), one commit titled "Add files via upload", last pushed 2026-11-05.
It is a Streamlit app titled "Card Rewards Optimizer". This note records what it does, what Spec 3 ports and
what it drops. **No code has been copied yet.** Each piece is ported in the Rewards phase that needs it (see
[`docs/plan.md`](../../../docs/plan.md)).

## What the existing app is

A decision-science portfolio project: given monthly spending in 8 categories, a limit on how many cards to
carry and a "hassle cost" per card, it picks the best **wallet** (set of cards) and says which card to use for
each category. About 25 KB in total:

| File | Size | What it is |
|---|---|---|
| `optimizer.py` | 7.4 KB | The model: a mixed-integer linear program solved with SciPy's HiGHS (`scipy.optimize.milp`) |
| `cards.json` | 2.4 KB | 8 cards, 8 categories, a file-level note ("compiled Nov 2026") |
| `test_optimizer.py` | 2.2 KB | 10 pytest tests |
| `app.py` | 3.9 KB | The Streamlit page (sidebar inputs, wallet, allocation table, wallet-size chart) |
| `README.md`, `requirements.md`, `decision_log.md`, `ai_development_process.md` | 10 KB | Write-ups |
| `requirements.txt` | | numpy, scipy, pandas, streamlit, pytest (lower bounds only) |

## Verified here

Checked on 2026-12-02 by rebuilding the layout the README describes in a scratch folder (nothing was changed
in the old repository):

- **All 10 tests pass** (SciPy, NumPy, pytest; no other dependency).
- **The README's sample table reproduces exactly** for the $22,700 household: flat 2% baseline $454; best
  1 card (Amex Blue Cash Preferred) $483; 2 cards (Citi Double Cash + Citi Custom Cash, groceries) $634;
  3 cards (Wells Fargo Active Cash + Amex Blue Cash Preferred + Citi Custom Cash, dining) $737; 4 cards $761.
- **The repository as uploaded does not run.** The README describes `data/cards.json`, `tests/` and `docs/`,
  but everything was uploaded flat at the root. `optimizer.py` looks for `data/cards.json` and
  `test_optimizer.py` adds its parent's parent to the path, so as stored it fails to load the card data. The
  README's links to `docs/…` and `data/cards.json` are also dead. (Read from the code; the uploaded layout
  itself was not executed.) Not our problem to fix there, but it is another reason to port rather than depend
  on it.

## What the maths does

- **Card terms per card:** annual fee, a base rate, and a list of bonus rules, each with categories, a rate and
  optional limits.
- **Three limit shapes:** an annual cap per bonus rule (Amex Blue Cash Preferred 6% on $6,000 of groceries);
  a `choose_one` rule where the cardholder picks a single bonus category (Citi Custom Cash 5%, Bank of America
  Customized Cash 3%); and a shared `cap_group` across rules (Bank of America: 3% choice plus 2% groceries share
  one $10,000 a year).
- **Value:** cash back minus annual fees minus a per-card hassle cost. Cash back only; points and miles are
  not valued.
- **Spend is allocated,** not assigned: when a cap runs out, the rest of that category moves to the next-best
  card, and the output shows the split.
- **Caps are annual.** Monthly and quarterly caps are modelled as annual ones, which assumes even spending (the
  author's own decision log, item 5).
- **Left out on purpose:** sign-up bonuses, first-year fee waivers, rotating 5% categories, issuer boosts such
  as Preferred Rewards, credit approval odds, APR.

## What Spec 3 ports

| Piece | Plan | Notes |
|---|---|---|
| **Rules maths** (rates, caps, choose-one, shared cap groups, fees, base rate) | **Port, then extract.** | In the old code it exists only as constraints inside the MILP, so there is no standalone "reward for this card and this spend" function. Phase 1 needs one: a plain, deterministic function (card, category, amount, spend so far) returning the reward and the rule that applied. That function is the single source of truth for every number. The MILP constraints become a second implementation checked against it. |
| **`cards.json`** | **Port the shape, redo the content.** | The structure (`categories`, `cards[]`, `bonuses[]`, `annual_cap`, `choose_one`, `cap_groups`) is sound and kept. The content has no source URL and no per-card date, and covers 8 cards. Phase 1 grows it to 25 cards, each with its public source URL and the date checked, and marks any term it cannot verify. The 8 existing cards are re-checked against their issuer pages, not copied across on trust. |
| **Tests** | **Port all 10, then add the golden set.** | They encode the acceptance criteria (one flat card is 2%, caps never exceeded, more cards never worse, fee card skipped when not worth it, negative spend rejected). Only the grocery-cap test is checked by hand ($6,000 × 6% + $6,000 × 1% − $95 = $325); the rest assert properties, not values. The 50-scenario golden set is hand-checked values. |
| **Wallet optimiser (MILP)** | **Open decision, for the Phase 1 plan.** | Spec 3's headline question is "which card for this purchase" (a lookup over the rules maths). "Which cards should I carry" is the old app's strength and a good portfolio story, but it pulls in SciPy (about 34 MB, with NumPy) into a free-tier image. Proposed: port it after the rules function exists, as a separate module that must agree with it, and decide at plan approval whether it ships in Phase 1 or later. |
| **Decision log and requirements** | **Reuse as input, do not copy.** | Their reasoning (optimiser over greedy, long-term value over sign-up bonuses, hassle cost, JSON data separate from code, SciPy over PuLP) becomes ADRs under `docs/decisions/` where it still holds. |
| **README sample result** | **Reuse as a golden case.** | The $22,700 household and its five outputs reproduce exactly, so they become hand-checked regression values. |

## What we drop

- **`app.py` and Streamlit.** The product is a FastAPI service on the shared platform; the interface is plain
  server-rendered or static pages like the other products, not a Streamlit process. Also drops pandas and
  Streamlit from the dependencies.
- **Rotating 5% categories as "excluded".** The old app left them out as unknowable; Spec 3 asks for rotating
  categories, so they come back as dated, per-quarter data with an activation flag, and the `choose_one`
  idea stays for cards that let the holder pick.
- **The monthly-as-annual simplification** where a card's cap is truly monthly: Phase 1 records the cap's own
  period, so a scenario can be computed by the issuer's rule, with annual as the explicit fallback.
- **`ai_development_process.md`:** a personal narrative still carrying its own "edit this in your own words"
  note. Not ported.
- **Pinned-nothing `requirements.txt`:** replaced by the shared `uv` lockfile.
- **The old repository's flat layout and dead links.** Left as it is.

## What the old app does not have

No LLM, no API, no authentication, no PII handling, no database, no source or date per card, no evaluation
set, no CI. Everything past the rules maths comes from the shared platform (gateway, auth, observability,
guardrails) and the later Rewards phases.
