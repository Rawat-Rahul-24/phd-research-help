"""UKRI opportunity scraper.

Searches ``https://www.ukri.org/opportunity/`` for PhD-related calls and parses each
opportunity page. Most UKRI ``/opportunity/`` entries are research grants, so we keep
only pages whose title or summary explicitly mention PhD, studentship, doctoral, DTP,
CDT, or postgraduate research. Country is inferred from the page/funder text where
possible; UK-wide calls default to England so they appear in the standard browse view.
"""
from __future__ import annotations

import re
from collections.abc import AsyncIterator
from urllib.parse import urljoin, urlparse

from selectolax.parser import HTMLParser

from ..config import sources_config
from ..core.http_client import HttpClient
from ..core.log import log_error, log_warning
from ..core.models import Studentship
from .base import Source

# PhD-related signals we require in the title or summary before yielding a record.
_PHD_TOKENS = {
    "phd", "ph.d", "studentship", "studentships", "doctoral", "doctorate",
    "dtp", "cdt", "centre for doctoral training", "doctoral training partnership",
    "postgraduate research", "postgraduate researcher",
}

_COUNTRY_HINTS = {
    "scotland": "Scotland",
    "edinburgh": "Scotland",
    "glasgow": "Scotland",
    "aberdeen": "Scotland",
    "dundee": "Scotland",
    "northern ireland": "Northern Ireland",
    "belfast": "Northern Ireland",
    "wales": "Wales",
    "cardiff": "Wales",
    "swansea": "Wales",
    "england": "England",
}


class UkriSource(Source):
    name = "ukri"
    rate_limit = 2.0
    # UKRI opportunities are UK-wide; let them through country enforcement.
    enforce_countries = False

    def __init__(self, client: HttpClient):
        super().__init__(client)
        cfg = sources_config().get("sources", {}).get(self.name, {})
        self.search_term: str = cfg.get("search_term", "phd")
        self.sort: str = cfg.get("sort", "closing_date")
        self.max_pages: int = int(cfg.get("max_pages", 20))

    async def run(self) -> AsyncIterator[Studentship]:
        seen: set[str] = set()
        page = 1
        while page <= self.max_pages:
            listing = self._listing_url(page)
            try:
                status, html = await self.client.fetch_text(listing, rate=self.rate_limit)
            except Exception as e:  # noqa: BLE001
                log_error("ukri: listing fetch failed", context={"page": page, "url": listing}, exc=e)
                break
            if status != 200:
                log_warning("ukri: listing returned non-200", context={"page": page, "status": status, "url": listing})
                break

            urls = _extract_opportunity_urls(html, "https://www.ukri.org", seen)
            if not urls:
                break

            for url in urls:
                try:
                    s = await self._parse_opportunity(url)
                except Exception as e:  # noqa: BLE001
                    log_error("ukri: parse opportunity failed", context={"url": url}, exc=e)
                    continue
                if s is not None:
                    yield s

            page += 1

    def _listing_url(self, page: int) -> str:
        base = "https://www.ukri.org/opportunity/"
        qs = f"?s={self.search_term}&filter_order={self.sort}"
        if page > 1:
            base = f"https://www.ukri.org/opportunity/page/{page}/"
        return f"{base}{qs}"

    async def _parse_opportunity(self, url: str) -> Studentship | None:
        status, html = await self.client.fetch_text(url, rate=self.rate_limit)
        if status != 200 or not html:
            return None

        tree = HTMLParser(html)
        title = _text(tree.css_first("h1, h2.opportunity-title"))
        if not title:
            return None

        title = re.sub(r"^Funding opportunity:\s*", "", title, flags=re.IGNORECASE).strip()

        summary_nodes = tree.css(".entry-content p") or tree.css("article.opportunity > p")
        summary = "\n".join(p.text(strip=True) for p in summary_nodes if p.text(strip=True)).strip()

        combined = f"{title}\n{summary}".lower()
        if not _looks_like_phd(combined):
            return None

        meta = _parse_meta(tree)
        funding_type = meta.get("funding type", "")
        funders = meta.get("funders", "")
        closing = _iso_from_closing_date(meta.get("closing date", ""))
        opening = _iso_from_closing_date(meta.get("opening date", ""))
        status = meta.get("opportunity status", "")
        total_fund = meta.get("total fund", "")
        award_range = meta.get("award range", "")

        country = _infer_country(combined, funders)
        apply_url = _extract_apply_url(tree, url)

        funding_amount = total_fund or award_range
        # UKRI calls are funded, but the money is a grant, not a personal studentship.
        funding_status = "Funded" if funding_type and "grant" in funding_type.lower() else "Funded"

        return Studentship(
            title=title.strip(),
            university_name=funders or "UKRI",
            country=country,
            project_url=url,
            source=self.name,
            apply_url=apply_url,
            funding_status=funding_status,
            funding_source=funders or "UKRI",
            funding_amount=funding_amount,
            deadline=closing,
            raw={
                "summary": summary,
                "opportunity_status": status,
                "funding_type": funding_type,
                "funders": funders,
                "total_fund": total_fund,
                "award_range": award_range,
                "opening_date": opening,
                "closing_date": closing,
            },
        )


def _extract_opportunity_urls(html: str, base: str, seen: set[str]) -> list[str]:
    """Return absolute opportunity URLs from a listing page, skipping duplicates."""
    tree = HTMLParser(html)
    urls: list[str] = []
    for item in tree.css(".opportunity, article.funding-opportunity, article.opportunity"):
        a = item.css_first(".ukri-funding-opp__link, h3 a, h2 a, .opportunity-title a")
        if a is None:
            continue
        href = (a.attributes.get("href") or "").strip()
        if not href:
            continue
        absolute = urljoin(base, href)
        if absolute in seen:
            continue
        seen.add(absolute)
        urls.append(absolute)
    return urls


def _text(node) -> str:
    return node.text(strip=True) if node is not None else ""


def _looks_like_phd(text: str) -> bool:
    """True if the combined title/summary contains PhD/studentship/doctoral/DTP/CDT signals."""
    lowered = text.lower()
    return any(token in lowered for token in _PHD_TOKENS)


def _parse_meta(tree: HTMLParser) -> dict[str, str]:
    """Parse the definition-list metadata on a UKRI opportunity page."""
    out: dict[str, str] = {}
    dl = tree.css_first("dl.opportunity__summary") or tree.css_first("dl.opportunity-meta") or tree.css_first("article.opportunity dl")
    if dl is None:
        return out
    dts = dl.css("dt")
    dds = dl.css("dd")
    for dt, dd in zip(dts, dds, strict=False):
        key = _text(dt).lower().rstrip(":")
        out[key] = _text(dd)
    return out


def _iso_from_closing_date(value: str) -> str | None:
    """Extract an ISO date from strings like '14 July 2026 4:00pm UK time'."""
    value = value.strip()
    if not value:
        return None
    # Strip the time portion and any trailing qualifiers.
    value = re.sub(r"\s+\d{1,2}:\d{2}[ap]m.*", "", value, flags=re.IGNORECASE)
    value = value.replace("UK time", "").strip()
    for fmt in ("%d %B %Y", "%d %b %Y", "%B %d, %Y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            from datetime import datetime

            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _infer_country(text: str, funders: str) -> str:
    """Best-effort country inference from page text and funder names."""
    combined = f"{text} {funders}".lower()
    for hint, country in _COUNTRY_HINTS.items():
        if hint in combined:
            return country
    # Default to England for UK-wide UKRI calls so they appear in the standard browse view.
    return "England"


def _extract_apply_url(tree: HTMLParser, opportunity_url: str) -> str | None:
    """Look for a funding-service or 'apply' link on the opportunity page."""
    fallback: str | None = None
    for a in tree.css("a"):
        href = (a.attributes.get("href") or "").strip()
        if not href:
            continue
        text = (a.text(strip=True) or "").lower()
        absolute = urljoin(opportunity_url, href)
        if "funding-service.ukri.org" in urlparse(absolute).netloc:
            return absolute
        if fallback is None and "apply" in text and "ukri" in absolute:
            fallback = absolute
    return fallback
