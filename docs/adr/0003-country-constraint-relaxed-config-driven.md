# ADR-0003: DB country CHECK constraint relaxed — countries are config-driven

- **Status:** Accepted
- **Date:** 2026-07-24
- **Context:** `phd_search/core/store.py` (`relax_country_check`), `config/settings.yaml`
  (`enabled_countries`, `scraper_enforce_countries`)

## Context

Earlier the `studentships` table had a hard-coded country CHECK constraint. Making the set of countries
config-driven (`config/settings.yaml`) conflicted with that constraint.

## Decision

The DB country CHECK constraint is relaxed (idempotent migration `relax_country_check`). The set of
in-scope countries is defined by `enabled_countries()` / `scraper_enforce_countries()` in config, enforced
at scrape time, not by the DB schema.

## Rationale

Config should be the single source of truth for which countries are in scope. A DB CHECK constraint
duplicating that list would drift and block legitimate rows whenever config changed.

## Consequences

- Do not re-introduce a hard-coded country CHECK constraint. Country scoping lives in config + the scraper.
- UK-wide calls (e.g. UKRI) set `enforce_countries = False` to bypass; they default to England so they
  surface in browse.