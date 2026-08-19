# Plan: Parse grouped/accordion opportunity pages in the HEI-generic scraper (LLM-first per-section extraction)

## Problem

The current `hei-generic` scraper assumes **one URL = one studentship**. For the University of Glasgow (and many other HEIs), funded PhD opportunities are not published as individual advert pages. Instead they are grouped on a single page inside accordion or heading-section blocks (e.g. the Glasgow engineering division pages and the CoSS "Latest PhD opportunities" page). The scraper currently:

1. Starts from the Glasgow A-Z landing page.
2. Follows subject-area links it thinks are opportunities.
3. Rejects them at detail-parse time because they are still listings.
4. Never reaches the real grouped project pages, or, if it does, tries to store the whole page as one malformed studentship.

Result: 102 fetches, 0 upserts, and the older Glasgow rows expired.

## Goal

Make `hei-generic` able to **extract multiple distinct studentships from one grouped page**. The user still only supplies a high-level entry URL; the scraper navigates to grouped pages, splits them into sections, and extracts one `Studentship` per section. LLM is used as the primary extraction engine for each section; heuristics act as a fast DOM splitter and a fallback when LLM is disabled.

## High-level approach

1. Detect grouped opportunity pages by looking for common markup patterns:
   - Accordion pairs: `div.heading_opener` / `div.content_opener` (Glasgow's standard pattern).
   - Generic fallback: `h2`/`h3` section headings followed by project-signal content.
2. If a page is grouped, split it into sections **heuristically** using the DOM. This is cheap and reliable for common accordion/list layouts.
3. For each section, extract structured studentship fields. **LLM is the preferred extractor** when enabled; if disabled or if the LLM call fails, fall back to the existing heuristic extractors (`_extract_deadline`, `_extract_funding`, `_extract_supervisor`, etc.).
4. Keep normal single-opportunity parsing untouched for pages that are not grouped.
5. Fix the missing `funding_info` table migration and the Glasgow config typo so the feature is actually usable.

## Why split by DOM before calling the LLM?

- An LLM can read a whole grouped page and return a JSON list of opportunities, but structured-list JSON from long pages is brittle (missed items, invented fields, malformed arrays).
- Splitting the page into sections first gives the LLM a focused, short context per project, which is more accurate and easier to cache/retry.
- The DOM splitter is reusable across HEIs and does not require an API call.
- If the LLM is disabled, the same sections are still available for heuristic extraction, so grouped pages work in both modes.

## Detailed changes

### 1. Data model / deduplication

- Add `dedupe_hint: str | None = None` to `Studentship`.
- Update `dedupe_key()` to accept an optional `extra` string and include it in the hash when provided.
- Use the section fragment/index as `dedupe_hint` for grouped-page rows so multiple projects on the same URL do not collide when title/supervisor/deadline are similar.

Files: `phd_search/core/models.py`, `phd_search/core/normalize.py`, `phd_search/core/store.py`

### 2. Grouped-page detection and section extraction in `phd_search/sources/hei_generic.py`

Add helpers:

- `_extract_grouped_sections(tree, url, hei) -> list[SectionDict]`
  - Fast path: `div.heading_opener` + `div.content_opener` pairs. Use the `h2/h3/h4` inside the heading as the title and the paired content div as the body.
  - Fallback: scan `h2`/`h3` headings in document order and collect following nodes until the next heading of the same or higher level. Keep only sections whose title is not generic and whose body has at least one project signal (supervisor, funding, deadline, email, apply link).
  - Capture any nearby anchor/`id` for a URL fragment and store it in `project_url` + `dedupe_hint`.
- `_page_is_grouped_opportunities(tree, body_text, url, hei) -> bool`
  - True if `_extract_grouped_sections` returns at least 3 valid project sections.

### 3. LLM-first per-section extraction

Add `_extract_grouped_section_with_llm(client, section_text, section_title, url, hei_name, country) -> dict[str, Any]`.

Schema returned by the LLM:
- `title`: project/studentship title (prefer section title if the LLM returns none).
- `description`: one-paragraph plain-text summary.
- `deadline`: application deadline as YYYY-MM-DD or raw text.
- `funding_status`: one of `Funded`, `Self-funded`, `Partially funded`, or null.
- `funding_amount`: stipend/salary amount if given.
- `funding_source`: funding body or scholarship name if mentioned.
- `supervisor_name`: lead supervisor full name with title.
- `supervisor_email`: personal supervisor email.
- `apply_url`: application URL literally in the text.
- `disciplines`: up to 3 relevant academic disciplines/fields.

Prompt rules:
- The input is a single project section cut from a larger page.
- Do not invent values, URLs, emails, or dates that are not in the text.
- If the section is not actually a project advert (e.g. a theme heading or generic blurb), return `null` for the title or set `skip: true`.

Fallback: if LLM is disabled or returns `_llm_error`, use the existing heuristics on the section text and title.

### 4. Detail parsing changes

- Refactor `_parse_detail_page` so it:
  - First checks if the page is grouped; if so, calls `_parse_grouped_page` and returns `list[Studentship]`.
  - Otherwise returns the existing single `Studentship | None`.
- Add `_parse_grouped_page(url, hei) -> list[Studentship]`:
  - Extract sections using `_extract_grouped_sections`.
  - For each section:
    - If LLM enabled, call `_extract_grouped_section_with_llm`.
    - Otherwise, or on LLM failure, run heuristics (`_extract_deadline`, `_extract_funding`, `_extract_supervisor`).
  - Compute `apply_url`: prefer a link inside the section that looks like an application/form; fall back to the page-wide apply URL.
  - Set `project_url = base_url + fragment` if a fragment is available, else `base_url`.
  - Set `disciplines` from LLM result or by classifying section text.
  - Apply the existing `require_discipline_match` / `keep_unmatched` skip logic per section.
  - Set `dedupe_hint` to the fragment or section index.
  - Tag `raw["grouped_page"] = True` and `raw["section_title"] = ...`.
- Update `_crawl_hei` to accept either a single `Studentship` or a `list[Studentship]` from the parser and yield each item.

### 5. Discovery/classification changes

- In `_heuristic_classify_page`, detect grouped pages early: if `_page_is_grouped_opportunities`, classify the page as `opportunity` (reason: "grouped opportunity page").
- In `_discover_pages`, treat grouped pages as opportunities so they get parsed, not just followed as listings.
- Post-process LLM classification: if the LLM says `listing` but the page is heuristically grouped, override to `opportunity`.

This lets the scraper start from `https://www.gla.ac.uk/postgraduate/research/`, follow subject landing pages as listings, and then reach division grouped pages that contain many real projects.

### 6. Funding-table migration fix

- Add `store.ensure_funding_tables(conn)` to the web-app lifespan in `phd_search/webapp/app.py` so existing databases get the `funding_info` / `studentship_funding_info` tables.

### 7. Config changes

- Fix the typo `UNiversity of Glasgow` → `University of Glasgow`.
- Set `listing_depth: 2` for Glasgow so the crawler can go from the A-Z page → subject page → division grouped page.
- Raise `max_opportunity_pages` / `max_pages_per_hei` for Glasgow because a single grouped page can contain 50+ projects.

### 8. Tests

- Add `tests/test_hei_generic.py` fixtures for a grouped accordion page (mimicking Glasgow engineering / social sciences) and assert multiple studentships are returned.
- Add a grouped-page test with LLM disabled to verify heuristic fallback.
- Add a grouped-page test with a fake LLM client to verify per-section LLM extraction.
- Add a test that a normal single-opportunity page still returns one studentship.
- Add `tests/test_normalize_dedupe.py` tests for the new `dedupe_key(extra=...)` behaviour.
- Add a test for `_page_is_grouped_opportunities` rejecting FAQ accordions on a normal page.
- Update existing `_parse_detail_page` tests that expect a single return: either wrap the result or keep them using a non-grouped fixture.
- Verify `pytest` and `ruff` pass.

## Expected outcome for Glasgow

With `listing_url: https://www.gla.ac.uk/postgraduate/research/` and `listing_depth: 2`:

1. `/postgraduate/research/` → A-Z listing.
2. Subject pages (e.g. `/postgraduate/research/autonomoussystems/`) → listings that link to division grouped pages.
3. Division grouped pages (e.g. `/schools/engineering/research/asc/phd/`) → detected as grouped opportunities, parsed into 40–50 individual studentships each.
4. The CoSS "Latest PhD opportunities" page (a separate HEI entry if added) → parsed into 4–6 scholarship rows.

## Risks / mitigations

- **LLM cost/latency on grouped pages**: one grouped page may contain 50 sections. We can limit LLM calls with a per-page cap (e.g. `llm_max_sections_per_page`, default 30) and fall back to heuristics for the rest.
- **False positives on FAQ accordions**: grouped detection requires ≥3 sections and at least one project signal per section (supervisor, funding, deadline, email). FAQs will not have these signals.
- **Generic page treated as grouped**: pages like "Postgraduate research opportunities A-Z" have generic h1 but the section titles are real project titles, so grouping is correct.
- **Duplicate titles on the same page**: `dedupe_hint` prevents collisions. Titles should be distinct in practice.
- **LLM disabled**: the whole flow works heuristically; LLM can be enabled later for richer extraction.
- **Performance**: parsing a 50-project page means up to 50 LLM calls. Cap sections and use caching (the existing LLM cache covers this).

## Rollout plan

1. Implement grouped detection/extraction and update the parser signature.
2. Add LLM per-section extraction helper.
3. Update `_crawl_hei`, `_discover_pages`, and classification.
4. Update dedupe model + store.
5. Add lifespan migration for funding tables.
6. Update Glasgow config.
7. Add tests.
8. Run live smoke test on Glasgow and confirm rows appear in the DB/browse UI.
