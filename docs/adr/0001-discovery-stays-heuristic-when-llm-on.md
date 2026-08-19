# ADR-0001: Discovery stays heuristic even when LLM extraction is on

- **Status:** Accepted
- **Date:** 2026-07-24
- **Context:** `phd_search/sources/hei_generic.py`

## Context

The HEI-generic scraper can use an LLM for extraction (`use_llm` / `llm_enabled`). A natural temptation is
to also let the LLM *discover* which pages are opportunities/funding pages, replacing the heuristic BFS.

## Decision

Discovery stays heuristic (BFS over internal links with page/link classification budgets). The LLM is used
for **extraction only**, not discovery.

## Rationale

The heuristic BFS reaches deeper scholarship/project pages (e.g. `/scholarships/stfc/`) that the LLM
page/link classifier misses. Treating LLM as extraction-only keeps coverage high while still improving field
quality where the LLM is strong.

## Consequences

- A source's `max_pages_per_hei` / `max_listing_pages` / `max_opportunity_pages` / `max_funding_info_pages`
  budgets are the real coverage control, even with LLM on.
- Do not "simplify" by routing discovery through the LLM — coverage will silently drop.