# ADR-0002: Funding links are recomputed, not stored at scrape time

- **Status:** Accepted
- **Date:** 2026-07-24
- **Context:** `phd_search/core/store.py` (`recompute_funding_links`), `studentship_funding_info` junction

## Context

`Studentship` and `FundingInfo` rows are scraped independently. They need to be linked so the webapp can
show "Potential funding" on a studentship detail page.

## Decision

Funding links are **not** written during scraping. After each source run, `runner` calls
`store.recompute_funding_links()`, which rebuilds the `studentship_funding_info` junction table by matching
HEI and overlapping disciplines. Links with no discipline overlap become `university_wide` matches.

## Rationale

Discipline tags and funding pages can arrive in separate source runs and be refined later (re-classification,
new funding pages). Recomputing from current state means links are always consistent with the latest data,
with no per-row bookkeeping at scrape time.

## Consequences

- The junction table is disposable — it is rebuilt, not appended. Don't try to hand-edit links.
- Adding a new match strategy means changing `recompute_funding_links`, not the sources.