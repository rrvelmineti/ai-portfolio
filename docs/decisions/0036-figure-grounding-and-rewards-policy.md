# 0036 · Figure grounding and the Rewards guardrails

Status: accepted

## Context

The Rewards agent answers with a model that calls the rules engine as tools. Models mis-remember
rates, round, and subtract wrongly, and a wrong dollar figure about money is the worst failure the
product can have. Claims has a verifier for its narration (ADR 0019) that is tied to its own fact
sheet; products cannot import each other, and Query Desk's CSV verifier was never ported. The Rewards
policy file was an example from phase 0 (tools `lookup_offer`, `list_programmes`, `estimate_points`).

## Decisions

1. **A generic figure check in `core/guardrails` (`figures.py`).** It extracts money, percentages,
   points/miles and cents from an answer and requires each to appear in a tool result or in the user's
   own question. Values compare as numbers (`60` = `60.00`), the kind must match (`$6` is not `6%`),
   nothing is rounded or derived. Plain counts ("three cards") are not figures.
2. **Tools return the arithmetic.** `best_card` returns the margin over the runner-up; `optimise_wallet`
   returns each card's marginal value and the gain over the flat baseline. The model never subtracts.
   A figure the model computed itself is, by construction, unsupported.
3. **Tool results say what a number is.** A number counts when its key names the unit (`*_usd`, `*_pct`,
   `*points*`/`*miles*`, `*cents*`; the earliest token in the key wins) or when it sits in a string
   written with its unit (`"$95"`, `"2%"`). Rates are returned as percentages, not fractions.
4. **The module only judges.** The caller decides what a failure means. The agent (next PR) allows one
   repair attempt, then blocks the answer and returns a templated answer built from the tool results,
   and counts repairs and blocks per eval run.
5. **Rewards policy** (`policies/rewards-advisor.yaml`): the tool allowlist is `best_card`,
   `optimise_wallet`, `card_details`; no link domains. Refusals: investment advice (input and output),
   debt advice, credit-approval odds and tax advice (input only, so a legitimate answer that mentions a
   fee or a deduction is not blocked). "Which card should I apply for" is in scope and has a test.
6. **Card numbers** are masked by the existing PII guard before they reach a model or a log; tests cover
   Visa, Mastercard and Amex test numbers with spaces, dashes and none.
7. **The shared injection corpus** (`eval/injection`) is run through Rewards' guard: every chat attack
   is blocked before the model (so none can call a tool), and no benign corpus question is refused by
   the Rewards policy.
8. **Near misses are tested both ways** (`eval/rewards/near_miss.jsonl`): paying a tax bill or insurance
   premiums with a card, balance-transfer offers and foreign transaction fees are answered; moving debt to a
   balance-transfer card, lowering tax and approval odds are refused, each for the right reason. The counts are
   in `products/rewards-advisor/docs/guardrails-results.md`, and a test fails if the doc drifts.

## Consequences

- A correct answer that quotes a figure the tool did not return in that exact form (for example a rounded
  `$60`) is blocked; tools must return the figure the answer will quote.
- Refusals come from code, so they do not depend on what a model decides.
- Topic phrases are blunt: a question about debt that is really about a card feature may be refused.
  The in-scope test list guards the common rewards questions; add to it when a real one is refused.
- `core/**` changed, so merging redeploys the Claims demo once.
