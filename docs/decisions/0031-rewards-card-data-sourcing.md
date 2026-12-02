# 0031 · Where card terms come from, and what "verified" means

Status: accepted

## Context

Card terms are public, change several times a year and are easy to get wrong from memory. Synthetic
data only applies to customer and personal data; product terms are public facts about financial
products and are the content of this product, so they are real, dated and cited.

## Decisions

1. **Every card file has a `source_url` (the issuer's own public page) and a `checked_on` date.** A page
   the terms were also read from goes in `extra_sources`.
2. **Every term has a status and an evidence level.** Evidence is `page` (the full issuer page was read)
   or `excerpt` (a search snippet only). `verified` means the issuer's text states it AND either the full
   page was read or a second, different issuer source agrees (`corroborated_by`); the schema refuses a
   `verified` excerpt without one. `unverified`: it could not be confirmed (one source only, the page was
   unreachable, the text conflicted, or an amount was missing). `policy`: a deliberate valuation choice.
   Nothing is silently guessed: an unverified term is excluded from results by default.
3. **Third-party review sites are not sources.** They were used to notice conflicts (Discover's Q3 2026
   list, Citi's "special travel offer" date), and the issuer's page decided.
4. **Read on 2026-12-02**, by search excerpts only: no full issuer page has been read, so no term has
   `page` evidence. Of 140 terms, 119 are verified (each with a second issuer source), 9 are `policy`
   (points at 1 cent) and 12 are unverified. Five cards carry named unverified terms: Apple Card (the
   issuer page could not be retrieved, so every term, including the fee and base rate), Amex Platinum
   (the 5x flight rate; the card page's excerpt shows a $500,000 a year cap, but the owner keeps it
   unverified until they check it), Citi Custom Cash (the portal bonus dates conflict), Chase Freedom
   Flex (the 2026 Q3 and 2027 Q1 rotating categories, one Chase source) and Discover it (four rotating
   quarters, one source each).
5. **Closed cards stay in the set, flagged, and are not recommended to people who cannot get them.**
   Every card has `open_to_new_applicants`; a closed one names the issuer notice (`closed_source`). Citi
   stopped taking Custom Cash applications on 2026-05-28. `best_card` leaves a closed card out (listing it
   in `Ranking.excluded`) unless the user says they hold it (`Options.held_cards`), and then ranks it with
   a `closed_to_new` warning. Pricing a closed card by name still works. That every other card is open is
   an assumption from the application offers seen, not a verified fact.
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
