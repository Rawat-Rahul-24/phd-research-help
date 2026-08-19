# ADR-0006: Past-deadline opportunities are dropped at scrape time, never ingested

- **Status:** Accepted
- **Date:** 2026-07-25
- **Context:** `phd_search/core/runner.py` (`scrape_sources`), `phd_search/sources/hei_generic.py`
  (`_deadline_accepted`), `config/settings.yaml` (`skip_past_deadline`)

## Context

Sources such as jobs.ac.uk keep adverts live after their application deadline has passed. The scrapers
for jobs.ac.uk, ukri, and uni-direct had no scrape-time deadline filter, so lapsed adverts were ingested
as `status='open'` and only later flipped to `expired` by an expiry run (or, worse, mass-`closed` by the
global-expiry bug — see ADR-0005). hei-generic already filtered past deadlines per-HEI via
`skip_past_deadline` (default true), but that protection was not universal.

## Decision

A universal past-deadline gate lives in the runner: `scrape_sources` drops any `Studentship` whose
`deadline` is a valid ISO date earlier than today, before upsert, controlled by the global
`config/settings.yaml` flag `skip_past_deadline` (default `true`). hei-generic retains its per-HEI
`skip_past_deadline` override (it filters before yielding, so the runner gate is a no-op for it).

Unparseable or missing deadlines are never dropped by this gate — a row is only dropped when we can
positively parse a date and confirm it is in the past.

## Consequences

- No source can ingest an opportunity whose deadline has already passed. Expired adverts never enter the
  DB as `open`, so they cannot pollute browse or be mass-closed by a later expiry run.
- The `expired` status now only arises from per-source expiry of a row whose deadline passed *after* it
  was ingested (ADR-0005), not from ingesting already-lapsed adverts.
- To ingest past-deadline rows for a special case, set `skip_past_deadline: false` in settings (global) —
  there is intentionally no per-source override on the runner gate; hei-generic's per-HEI override is the
  only finer-grained control.