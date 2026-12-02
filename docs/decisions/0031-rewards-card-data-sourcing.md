# 0031 · Where card terms come from, and what "verified" means

Status: accepted

## Context

Card terms are public, change several times a year and are easy to get wrong from memory. Synthetic
data only applies to customer and personal data; product terms are public facts about financial
products and are the content of this product, so they are real, dated and cited.

## Decisions

1. **Every card file has a `source_url` (the issuer's own public page) and a `checked_on` date.** A page
   the terms were also read from goes in `extra_sources`.
2. **Every term has a status.** `verified`: the issuer's page, read on `checked_on`, states it.
   `unverified`: it could not be confirmed (the page was unreachable, the text conflicted, or an amount
   was missing). `policy`: a deliberate valuation choice. Nothing is silently guessed: an unverified
   term is excluded from results by default.
3. **Third-party review sites are not sources.** They were used to notice conflicts (Discover's Q3 2026
   list, Citi's "special travel offer" date), and the issuer's page decided.
4. **Read on 2026-12-02**, by search and page excerpts. 22 of the 25 cards are fully verified. Three carry
   named unverified terms: Amex Platinum (the 5x flight rate has a points cap whose amount was not on
   the page), Citi Custom Cash (the portal bonus dates conflict) and Apple Card (the issuer page could
   not be retrieved, so every term, including the fee and base rate, is unverified).
5. **Closed cards stay in the set, flagged.** Citi stopped taking Custom Cash applications on
   2026-05-28; existing cardholders keep it, so it ranks with a `closed_to_new` warning.
6. **What is left out is written down** in each file's `excluded_by_design` (sign-up bonuses,
   credits) and on the results page, so a reader knows an absence is a decision.
7. **Refreshing** means re-reading the issuer page, editing the JSON, bumping `checked_on` and re-running
   the golden set. A scheduled staleness check is not added (it would turn every quarter into a failing
   build); the results page shows each date instead.

## Consequences

- A user-visible answer can say "terms checked on <date> at <issuer URL>".
- The 25-card list was approved as proposed; the proposal named 24 cards, and Wells Fargo Autograph
  Journey was added to reach 25.
- Restaurant, grocery and similar merchant-code classification varies by issuer and merchant; the
  engine takes a category as given, so a misclassified merchant is outside what it can know.
