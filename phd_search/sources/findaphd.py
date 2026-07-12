"""FindAPhD source — best-effort, Cloudflare-gated.

FindAPhD sits behind a strict Cloudflare challenge that blocks even a headless Chromium
(returning 403 with a CF challenge page). Per the plan this is enrichment-only with a
manual fallback: the source tries a real browser, yields nothing if blocked, and never
crashes the run. ``manual_urls()`` prints the search URLs for the user to paste into a
normal browser; results can be imported later if/when an import path is added.

Discipline and country path segments are configured in ``config/sources.yaml``.
"""
from __future__ import annotations

from collections.abc import AsyncIterator, Iterable

from selectolax.parser import HTMLParser

from ..config import sources_config
from ..core.browser import BrowserError, BrowserSession
from ..core.models import Studentship
from .base import Source

_BASE = "https://www.findaphd.com/phds/"


class FindAPhDSource(Source):
    name = "findaphd"
    rate_limit = 5.0

    def __init__(self, client):  # noqa: ANN001
        super().__init__(client)
        cfg = sources_config().get("sources", {}).get("findaphd", {})
        self._disciplines = list(cfg.get("disciplines", []))
        self._countries = list(cfg.get("country_segments", ["united-kingdom"]))

    async def run(self) -> AsyncIterator[Studentship]:
        try:
            async with BrowserSession() as browser:
                try:
                    for url in _iter_urls(self._disciplines, self._countries):
                        try:
                            # domcontentloaded (not networkidle): Cloudflare's challenge page keeps
                            # the network busy indefinitely, so networkidle would hang. A 403 lands
                            # immediately and we move on.
                            status, html = await browser.fetch(url, retries=0, wait_until="domcontentloaded")
                        except BrowserError:
                            continue
                        if status != 200:
                            # Cloudflare 403 — expected; nothing to yield from this URL.
                            continue
                        async for s in _parse_results(html, url, self.name):
                            yield s
                finally:
                    self.fetches += browser.fetches
        except BrowserError as e:
            # Playwright/binary missing or browser couldn't start — log and end gracefully.
            print(f"[findaphd] browser unavailable — {e}")
            return

    def manual_urls(self) -> list[str]:
        return _iter_urls(self._disciplines, self._countries)


def manual_urls() -> Iterable[str]:
    """URLs to paste into a browser (manual fallback when Cloudflare blocks the scraper)."""
    cfg = sources_config().get("sources", {}).get("findaphd", {})
    return _iter_urls(list(cfg.get("disciplines", [])), list(cfg.get("country_segments", ["united-kingdom"])))


def _iter_urls(disciplines: list[str], countries: list[str]) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    # Discipline-first (e.g. /phds/human-geography/), then country segments.
    for d in disciplines:
        u = f"{_BASE}{d}/"
        if u not in seen:
            seen.add(u)
            urls.append(u)
    for c in countries:
        u = f"{_BASE}{c}/"
        if u not in seen:
            seen.add(u)
            urls.append(u)
    return urls


def _parse_results(html: str, page_url: str, source_name: str) -> AsyncIterator[Studentship]:
    """Parse FindAPhD result rows if the page rendered (server-rendered ``resultsRow``)."""
    tree = HTMLParser(html)
    rows = tree.css(".resultsRow, .resultRow, article.result, .card.result")
    for row in rows:
        title_a = row.css_first("a")
        title = (title_a.text(strip=True) if title_a else "").strip()
        href = title_a.attributes.get("href", "") if title_a else ""
        if not title or not href:
            continue
        from urllib.parse import urljoin

        project_url = urljoin(page_url, href)
        # University is usually in a sub-element labelled by institution.
        uni_node = row.css_first(".resultInstLink, .institution, .uni")
        uni = uni_node.text(strip=True) if uni_node else None
        low = row.text(separator=" ", strip=True).lower()
        yield Studentship(
            title=title,
            university_name=uni or "",
            country="",  # FindAPhD country inferred from the segment, resolved later.
            project_url=project_url,
            source=source_name,
            funding_status="Funded" if "funded" in low else None,
            disciplines=(),
            raw={"listing_url": page_url},
        )