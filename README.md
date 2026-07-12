# phd-search-help

A Python toolkit that scrapes **funded PhD studentships** across England, Scotland, and
Northern Ireland (Wales excluded) in social-science / environment-economics fields, stores
them in SQLite, and serves a searchable local web app.

## Scope & fields

Geography, Human Geography, Sustainable Development, Economics, Development Studies,
Geography and Environment, International Development, Migration Studies, Sustainable
Heritage, Economic Geography, Environmental Economics, Human Geography and Urban Studies,
Tourism Studies, and related fields.

Per studentship we capture: university, country, field(s), project title, funding
status/source/amount, deadline, supervisor name + email + area of expertise (where
available), and source URL(s).

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,llm]"            # [llm] only if you use OpenAI/Anthropic/Gemini; Ollama is included by default
playwright install chromium          # only needed for browser-backed sources

python -m phd_search init-db          # create SQLite schema
python -m phd_search load-seed       # load HESA + OfS HEI universe (filters out Wales)
python -m phd_search scrape jobs.ac.uk
python -m phd_search scrape sgsss aries wrdtp panorama gw4 mgsdtp
python -m phd_search harvest-supervisors   # mine advert/project pages for supervisor info
python -m phd_search enrich-supervisors     # fill email + expertise from profile pages
python -m phd_search scrape findaphd  # best-effort; may yield 0 if Cloudflare blocks
python -m phd_search scrape uni-direct  # QUB + Ulster (NINE DTP partners)
python -m phd_search expire            # mark missed rows expired/closed
python -m phd_search serve            # http://localhost:8000
```

Or, as a single end-to-end command:

```bash
python -m phd_search refresh           # scrape all sources + harvest + enrich + expire
```

## Commands

| Command | What it does |
|---|---|
| `init-db` | Create the SQLite schema (idempotent). |
| `load-seed` | Load the HESA + OfS HEI universe (filters out Wales). |
| `scrape [source…]` | Run source scrapers and upsert. Omit args for all enabled sources. `--refresh` bypasses the disk cache. |
| `harvest-supervisors` | Mine each studentship's detail/project page for supervisor name/email/profile. |
| `enrich-supervisors` | Two-hop scrape to fill supervisor email + expertise from profile pages. |
| `repair-supervisors` | Recover real supervisor names where a source grabbed a non-person link. |
| `refresh` | Full re-run: scrape all sources → harvest → enrich → expire. The command to run each cycle. |
| `expire` | Mark studentships not re-seen this run as `closed`/`expired`. |
| `stats` | Print summary statistics (counts by source/country, supervisors with email). |
| `serve` | Serve the local web app (binds 127.0.0.1). |
| `export-csv` | Export studentships (joins supervisor email/expertise/profile) with a personal-use warning header. `--all` or `--open-only`. |
| `schedule` | Run `refresh` on a daily schedule (off by default). `--once` runs a single refresh now. |
| `manual-findaphd` | Print FindAPhD URLs to paste into a browser (Cloudflare manual fallback). |

## Important — personal use only

- The web app binds to `127.0.0.1` and shows summaries that link out to the original source.
- jobs.ac.uk Terms permit retrieval for personal/research use but **prohibit republishing**.
  Do not deploy this app publicly, redistribute the database, or expose scraped content.
- Supervisor email addresses are stored for your personal search use only — do not export or
  share them. The `export-csv` command includes a warning header.
- Be a polite scraper: the tool rate-limits per domain, respects `robots.txt`, and caches
  responses to disk so re-runs do not re-hit servers.

## Re-running

PhD recruitment is seasonal (peaks ~Nov–Feb and ~Mar–May) and deadlines pass quickly, so this
is a re-runnable tool. Re-run `refresh` regularly during peak season; it sweeps stale rows to
`expired`/`closed`. Re-runs without `--refresh` hit the on-disk cache (no politeness cost) and
update `last_seen` on every surviving row, so a daily tick is cheap.

To run a daily refresh unattended (off by default — invoke explicitly):

```bash
python -m phd_search schedule --at 06:00   # blocks; runs refresh daily at 06:00 local; Ctrl-C to stop
python -m phd_search schedule --once       # single refresh now, then exit
```

`schedule` uses only the standard library (no extra dependency). Re-runs hit the disk cache, so
a daily tick is cheap.

## Using an LLM for extraction (optional)

The scraper can call an LLM to extract structured fields from raw web-page text, which lets
you drop most hand-written CSS selectors and site-specific parsers.

1. Edit `config/settings.yaml`:
   ```yaml
   llm:
     enabled: true
     provider: ollama          # ollama | openai | anthropic | gemini
     model: "gemma4"           # or e.g. llama3.3, gpt-4o-mini, claude-3-5-haiku-20241022
     host: "https://ollama.com"  # DEFAULT: Ollama Cloud; change to http://127.0.0.1:11434 for local server
     api_key_env: OLLAMA_API_KEY
   ```
2. Set the API key in your environment:
   ```bash
   export OLLAMA_API_KEY="your-ollama-cloud-key"   # create one at ollama.com/settings/keys
   ```
3. Enable LLM extraction where you want it:
   - `hei-generic` detail pages: set `use_llm: true` per HEI in `config/sources.yaml`, or
     set `llm_enabled: true` for all HEIs.
   - Supervisor profile enrichment: set `llm.extract_supervisors: true` in
     `config/settings.yaml`, or `llm_extract: true` per university in
     `config/universities_seed.yaml`.
   - `uni-direct` parser: use `parser: llm` in a `direct_scrape` entry; then only
     `url` and `funding_source` are needed.

LLM responses are cached on disk under `data/cache/llm/` so re-runs are cheap and
deterministic. If the LLM is not configured, the existing heuristic/selectors continue to
work unchanged.

## Limitations

- **FindAPhD** sits behind Cloudflare and frequently returns 403 to automated clients; the
  Playwright source is best-effort and may collect nothing. Use `--manual-findaphd` to get a
  list of URLs to paste into a browser.
- **Supervisor email coverage** is partial (~50%): many adverts do not link to a supervisor
  profile page. SGSSS is the exception — it publishes emails directly in its listing.
- **Per-university page markup** varies widely and changes on redesign; the supervisor
  enrichment selectors in `config/universities_seed.yaml` are the main maintenance burden.
  Using the optional LLM extraction (see above) removes most of that burden.
- **LLM extraction costs tokens** and sends public web-page text to your chosen provider;
  keep personal-use constraints in mind.
- Field filters are approximate (keyword classifier); use full-text search as a fallback.

## License

MIT. See `LICENSE`.