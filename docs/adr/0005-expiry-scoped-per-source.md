# ADR-0005: Expiry is scoped per source, not global

- **Status:** Accepted
- **Date:** 2026-07-24
- **Context:** `phd_search/core/runner.py`, `phd_search/core/store.py`
  (`expire_unseen`, `expire_unseen_funding_info`)

## Context

A single-source scrape (e.g. "scrape only Glasgow" from the Tools page) should not mark other sources' rows
as expired just because they weren't seen this run.

## Decision

`runner` calls `store.expire_unseen(..., source=sname)` and `store.expire_unseen_funding_info(...,
source=sname)`. Expiry only affects rows belonging to the source just scraped.

## Consequences

- Single-source scrapes are safe to run; they refresh one source without touching others.
- The Tools page "Scrape selected sources" closes stale rows for the selected sources only; it does not
  harvest supervisors. "Run full refresh" is the complete cycle.
- If you add a new expiry path, keep it source-scoped. A global expiry on a partial run is a data-loss bug.

## Update (2026-07-25): global expiry path removed; source-scoped binding bug fixed

Two defects were found that together caused every non-Glasgow row to vanish from the browse UI:

1. **`refresh()` still ran a global `expire()` after scraping** — a no-source `expire_unseen` call that
   closed every open row not re-seen in that run, across all sources. When a source failed or wasn't
   re-scraped, its rows were closed anyway. This directly violated the decision above. Removed: `refresh()`
   now reports `expired` as the sum of per-source `studentships_closed` (captured in `scrape_sources`).
   The standalone `expire` CLI command, `/api/jobs/expire` route, `run_expire` job, and the Tools
   "Remove expired" button were also removed — a no-source expire with `last_seen < now` closes *all*
   open rows, so it had no safe use once per-source expiry is automatic.
2. **`store.expire_unseen(source=...)` had its params in the wrong order.** `source` was bound to the
   SET clause's `deadline < ?` placeholder, so `WHERE source=?` was bound to a date string and matched
   nothing — per-source expiry silently closed zero rows, leaving the global path as the only thing that
   ever closed rows. Fixed param order; pinned by `test_expire_source_scoped_only_touches_that_source`.

Recovery: 477 rows wrongly closed by the global path (deadline NULL or in the future) were reopened to
`open`; the 31 closed + 29 expired rows with past deadlines were left as legitimately hidden.