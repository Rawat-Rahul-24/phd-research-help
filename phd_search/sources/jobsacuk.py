"""jobs.ac.uk scraper — the primary source.

Crawls /search/<slug>/phd listing pages, then fetches each advert and parses the
schema.org JobPosting JSON-LD block + the description HTML for supervisor + funding prose.
Server-rendered, robots.txt permissive. See plan for field provenance.
"""
from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from urllib.parse import urljoin

from selectolax.parser import HTMLParser

from ..config import sources_config
from ..core.http_client import HttpClient
from ..core.log import log_error
from ..core.models import Studentship
from .base import Source

COUNTRY_REGION_MAP = {
    "England": "England",
    "Scotland": "Scotland",
    "Northern Ireland": "Northern Ireland",
    "Wales": None,  # excluded
    "NI": "Northern Ireland",
}

# UK city -> country fallback when JSON-LD addressRegion is missing.
CITY_COUNTRY_FALLBACK = {
    "edinburgh": "Scotland", "glasgow": "Scotland", "aberdeen": "Scotland",
    "dundee": "Scotland", "st andrews": "Scotland", "stirling": "Scotland",
    "belfast": "Northern Ireland", "coleraine": "Northern Ireland", "derry": "Northern Ireland",
    "londonderry": "Northern Ireland", "jordanstown": "Northern Ireland",
}


class JobsAcUkSource(Source):
    name = "jobs.ac.uk"
    rate_limit = 2.0

    def __init__(self, client: HttpClient):
        super().__init__(client)
        cfg = sources_config().get("sources", {}).get("jobs.ac.uk", {})
        self.slugs: list[str] = list(cfg.get("discipline_slugs", ["economics", "social-sciences-and-social-care", "physical-and-environmental-sciences"]))
        self.listing_template: str = cfg.get("listing_url", "https://www.jobs.ac.uk/search/{slug}/phd")
        self.page_size: int = int(cfg.get("page_size", 25))

    async def run(self) -> AsyncIterator[Studentship]:
        seen_urls: set[str] = set()
        for slug in self.slugs:
            for url in await self._collect_advert_urls(slug):
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                try:
                    s = await self._parse_advert(url, slug)
                except Exception as e:  # noqa: BLE001
                    # Skip individual failures; the run continues.
                    log_error("jobs.ac.uk: skip advert", context={"url": url, "slug": slug}, exc=e)
                    continue
                if s is not None:
                    yield s

    async def _collect_advert_urls(self, slug: str) -> list[str]:
        """Crawl the discipline-slug PhD listing, following its facet-form pagination."""
        urls: list[str] = []
        seen: set[str] = set()
        # jobs.ac.uk paginates via a facet form; startIndex is 1-indexed (1, 26, 51, ...).
        start = 1
        total_pages = 1
        page = 1
        while page <= total_pages and page <= 30:  # safety cap
            listing = (
                "https://www.jobs.ac.uk/search/?activeFacet=academicDisciplineFacet"
                "&sortOrder=1&pageSize=25"
                f"&startIndex={start}&academicDisciplineFacet%5B0%5D={slug}"
                "&jobTypeFacet%5B0%5D=phds"
            )
            try:
                status, html = await self.client.fetch_text(listing, rate=self.rate_limit)
            except Exception as e:
                log_error("jobs.ac.uk: listing fetch failed", context={"slug": slug, "listing": listing}, exc=e)
                break
            if status != 200:
                break
            total_pages = _parse_total_pages(html) or total_pages
            page_urls = _extract_advert_links(html, "https://www.jobs.ac.uk")
            new = [u for u in page_urls if u not in seen]
            if not new:
                break  # no new adverts -> end of results
            seen.update(new)
            urls.extend(new)
            page += 1
            start += self.page_size
        return urls

    async def _parse_advert(self, url: str, slug: str) -> Studentship | None:
        status, html = await self.client.fetch_text(url, rate=self.rate_limit)
        if status != 200:
            return None
        jsonld = _extract_jsonld(html)
        if not jsonld:
            return None
        title = jsonld.get("title") or ""
        if not title:
            return None

        org = jsonld.get("hiringOrganization", {}) or {}
        university_name = org.get("name") or ""
        department = (org.get("department") or {}).get("name") if isinstance(org.get("department"), dict) else None

        # Country from addressRegion, with city fallback.
        country = None
        city = None
        locations = jsonld.get("jobLocation") or []
        if isinstance(locations, list):
            for loc in locations:
                addr = (loc or {}).get("address", {}) or {}
                region = addr.get("addressRegion") or ""
                country = COUNTRY_REGION_MAP.get(region.strip(), country)
                city = addr.get("addressLocality") or city
        if country is None and city:
            country = CITY_COUNTRY_FALLBACK.get(city.strip().lower())
        if country is None:
            # Fall back to the hiring organization's known country (resolved later in CLI).
            country = "England"  # placeholder; resolved/university lookup may override

        deadline = _iso_from_datetime(jsonld.get("validThrough"))
        salary = ((jsonld.get("baseSalary") or {}).get("value") or {}) if isinstance(jsonld.get("baseSalary"), dict) else {}
        amount_gbp_raw = salary.get("value") if isinstance(salary, dict) else None
        amount_gbp: float | None = None
        if amount_gbp_raw is not None:
            try:
                amount_gbp = float(str(amount_gbp_raw).replace(",", "").strip())
            except (TypeError, ValueError):
                amount_gbp = None

        description = jsonld.get("description") or ""
        supervisor_name, supervisor_profile_url, apply_url = _parse_description(description, url)
        funding_status = _detect_funding_status(description)

        # Discipline prior from the slug we reached the advert through.
        from ..core.classifier import slug_prior

        disciplines = tuple(slug_prior(slug))

        raw = {
            "source_url": url,
            "slug": slug,
            "department": department,
            "description": _strip_tags(description)[:4000],
            "datePosted": jsonld.get("datePosted"),
            "addressRegion": jsonld.get("jobLocation", [{}])[0].get("address", {}).get("addressRegion") if jsonld.get("jobLocation") else None,
            "city": city,
        }

        return Studentship(
            title=title.strip(),
            university_name=university_name.strip(),
            country=country or "England",
            project_url=url,
            source=self.name,
            supervisor_name=supervisor_name,
            supervisor_profile_url=supervisor_profile_url,
            apply_url=apply_url,
            funding_status=funding_status,
            funding_amount=f"£{amount_gbp:,.0f}/yr" if amount_gbp else None,
            funding_amount_gbp=amount_gbp,
            deadline=deadline,
            disciplines=disciplines,
            raw=raw,
        )


def _parse_total_pages(html: str) -> int | None:
    m = re.search(r"Page\s+\d+\s+of\s+(\d+)", html)
    return int(m.group(1)) if m else None


def _extract_advert_links(html: str, base: str) -> list[str]:
    tree = HTMLParser(html)
    out: list[str] = []
    for node in tree.css('a[href^="/job/"]'):
        href = node.attributes.get("href", "")
        if not href:
            continue
        # Only advert detail pages: /job/<ID>/<slug>
        m = re.match(r"/job/[A-Z0-9]+/", href)
        if m:
            out.append(urljoin(base, href.split("?")[0]))
    # de-dup preserving order
    seen: set[str] = set()
    uniq: list[str] = []
    for u in out:
        if u not in seen:
            seen.add(u)
            uniq.append(u)
    return uniq


def _extract_jsonld(html: str) -> dict | None:
    tree = HTMLParser(html)
    for script in tree.css('script[type="application/ld+json"]'):
        text = script.text()
        if not text or "JobPosting" not in text:
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(data, list):
            data = data[0] if data else {}
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
        # Sometimes wrapped in @graph
        graph = data.get("@graph") if isinstance(data, dict) else None
        if isinstance(graph, list):
            for g in graph:
                if isinstance(g, dict) and g.get("@type") == "JobPosting":
                    return g
    return None


def _strip_tags(html: str) -> str:
    tree = HTMLParser(html)
    return tree.text(separator=" ", strip=True)


def _iso_from_datetime(value: str | None) -> str | None:
    if not value:
        return None
    # "2026-07-30T00:00:00+00:00" -> "2026-07-30"
    m = re.match(r"(\d{4}-\d{2}-\d{2})", value)
    return m.group(1) if m else value


def _parse_description(description: str, advert_url: str):
    """Extract supervisor name + profile URL and an apply URL from the description HTML.

    Only accept a supervisor link whose anchor text reads like a person's name
    ("Dr Jane Smith", "Professor X", "Jane Smith"). The advert description links to
    many things (funding pages, partners, "here", application portals) — grabbing the
    first link near "supervisor" produced nonsense supervisor names. A genuine
    supervisor profile link names the person.
    """
    if not description:
        return None, None, None
    tree = HTMLParser(description)
    supervisor_name = None
    supervisor_profile_url = None
    candidates: list[tuple[str, str, int]] = []  # (text, href, priority)
    for a in tree.css("a"):
        href = a.attributes.get("href", "") or ""
        text = a.text(strip=True)
        if not text or not href or not href.startswith("http"):
            continue
        if "jobs.ac.uk" in href or "apply" in href.lower():
            continue
        if not _looks_like_person(text):
            continue
        parent_txt = (a.parent.text(separator=" ", strip=True).lower() if a.parent else "")
        priority = 0 if "supervisor" in parent_txt else 1
        candidates.append((text, href, priority))
    if candidates:
        candidates.sort(key=lambda c: c[2])
        supervisor_name, supervisor_profile_url, _ = candidates[0]

    # Apply URL: first link whose text/anchor suggests applying.
    apply_url = None
    for a in tree.css("a"):
        href = a.attributes.get("href", "") or ""
        text = (a.text(strip=True) or "").lower()
        if href.startswith("http") and ("apply" in text or "apply" in href.lower() or "how to apply" in text):
            apply_url = href
            break

    return supervisor_name, supervisor_profile_url, apply_url


_PERSON_TITLE_RE = re.compile(r"^(Professor|Prof|Dr|Ms|Mr|Mrs|Miss)\.?\s+[A-Z][A-Za-z.'\-]+(?:\s+[A-Z][A-Za-z.'\-]+){0,2}$")
_PERSON_TWO_RE = re.compile(r"^[A-Z][a-z'\-]+(?:\s+[A-Z][a-z'\-]+){1,3}$")


def _looks_like_person(text: str) -> bool:
    t = text.strip().strip(",").strip()
    if not t or len(t) > 60 or "@" in t or "/" in t or t.lower() in {"here", "apply", "contact"}:
        return False
    return bool(_PERSON_TITLE_RE.match(t) or _PERSON_TWO_RE.match(t))


def _detect_funding_status(description: str) -> str | None:
    if not description:
        return None
    low = description.lower()
    if "fully funded" in low:
        return "Fully funded"
    if "fees and stipend" in low or "stipend" in low and "fee" in low:
        return "Fees + stipend"
    if "funded" in low:
        return "Funded"
    return None