# CONTEXT.md

Big-picture context for `phd-search-help`. **Read this before exploring or changing the codebase.**
It records the module boundaries, the data flow, and which seams you may change vs. which you must not.

## What this is

A re-runnable Python tool that scrapes **funded PhD studentships across England, Scotland, and
Northern Ireland** (Wales excluded) in social-science / environment-economics fields into SQLite,
served by a local FastAPI web app (127.0.0.1 only — personal use).

## Module map

```
phd_search/
├── cli.py                  Typer CLI entry: scrape / refresh / harvest / enrich / schedule / load-seed / export-csv
├── config.py               Loads config/*.yaml
├── core/
│   ├── runner.py           Orchestrates a source run: scrape → upsert → recompute links → expire (per-source)
│   ├── store.py            SQLite persistence. OWNS schema + all upserts/queries/migrations. (persistence seam)
│   ├── models.py           Dataclasses: Studentship, FundingInfo, Supervisor
│   ├── classifier.py       Discipline tagging driven by config/disciplines.yaml
│   ├── normalize.py        Field normalization
│   ├── llm.py              LLM provider abstraction (Ollama/OpenAI/Anthropic/Gemini) + disk cache
│   ├── llm_extract.py      Async structured-extraction prompts (studentship, funding, page/link classification)
│   ├── supervisor_enrich.py  Two-hop supervisor enrichment (harvest → repair → enrich)
│   ├── browser.py          Playwright fallback for JS-rendered pages
│   ├── http_client.py      httpx client
│   ├── robots.py           robots.txt + per-domain rate-limit respect
│   └── log.py
├── sources/                Per-source scrapers. Each implements the source protocol (base.py).
│   ├── base.py             Source protocol / base class   ← the source seam
│   ├── registry.py         Source registry (runner picks up registered sources)
│   ├── hei_generic.py      General per-HEI crawler: heuristic BFS discovery + optional LLM extraction
│   ├── ukri.py, findaphd.py, jobsacuk.py, gw4.py, wrdtp.py, aries.py, sgsss.py, mgsdtp.py, panorama.py
│   └── university_direct.py
├── seed/                   Seed data: HESA + OfS loaders → seed_merge into DB
└── webapp/                 FastAPI app (127.0.0.1)
    ├── app.py              Routes + templates
    ├── queries.py          All DB reads for the webapp   ← read seam (no writes here)
    └── jobs.py             Background scrape jobs (Tools page)
```

## Data flow

```
config/*.yaml  →  sources (httpx + Playwright fallback)
                 ↓ heuristic discovery (BFS) + optional LLM extraction
                 ↓ normalize + classify (disciplines.yaml)
               store.upsert_*  →  SQLite (phd_search/core/store.py owns schema)
                 ↓ store.recompute_funding_links()  (university + discipline overlap → junction table)
               runner.expire_unseen(source=...)     (per-source, so single-source runs don't kill others)
                                   ↓
               webapp (queries.py reads) → FastAPI on 127.0.0.1
```

One full cycle = `refresh`: scrape all sources → harvest supervisors → enrich → expire.

## Seams: what you may change vs. what you must not

- **Source seam (`sources/base.py` + `registry.py`):** add a new source by implementing the protocol and
  registering it. Don't reach into another source's internals or into `store` write paths from a source.
- **Persistence seam (`core/store.py`):** all schema changes and writes go through `store`. Sources and the
  webapp do not run raw SQL against the DB — they call `store` functions. The webapp's `queries.py` is
  read-only. Don't add a write path in the webapp.
- **Config seam (`config/*.yaml` + `config.py`):** countries, disciplines, sources, thresholds, and LLM
  settings are config-driven. Don't hardcode values that belong in config, and don't add DB constraints
  that duplicate config (the country CHECK constraint was deliberately relaxed — see ADR-0003).
- **LLM seam (`core/llm.py` + `llm_extract.py`):** LLM is opt-in and extraction-only. Heuristics are always
  the fallback. Discovery stays heuristic even when LLM is on (see ADR-0001). Don't make LLM a hard dependency.

## Privacy (hard constraints)

Personal use only. Web app binds 127.0.0.1. No republishing third-party data (jobs.ac.uk ToS). Supervisor
emails are personal-use-only — `export-csv` warns and never puts them in public artifacts. Respect
robots.txt and per-domain rate limits.

## Operational gotchas (non-obvious)

- Use `.venv/bin/python` — there are two venvs (`.venv` works, `venv` does not); `python` is not on PATH.
- After editing `config/disciplines.yaml`, run `python -m phd_search.cli load-seed` before scraping, or rows
  silently appear untagged (the `disciplines` table is only updated by `seed_merge.load_all()`).
- Supervisor emails live in the `supervisors` table (joined via `supervisor_id`); the `studentships` table
  has no `supervisor_email` column.
- `./check.sh` runs pytest + ruff — the mechanical "definition of done" gate.