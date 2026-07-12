"""ARIES NERC DTP (East of England) source.

Paginated static HTML listing of project cards. Each card has <h3>title</h3>,
<h4>university, department</h4>, <p>Supervisors ...</p>, and a "View Project" detail link.
Funding/deadline live on the detail pages; for this (environmental) source we capture
listing fields only and tag via the classifier. Funding source = NERC ARIES.
"""
from __future__ import annotations

import re
from collections.abc import AsyncIterator

from selectolax.parser import HTMLParser

from ..config import sources_config
from ..core.http_client import HttpClient, absolute
from ..core.models import Studentship
from .base import Source

_SUPERVISOR_RE = re.compile(r"(Professor|Dr|Prof|Mr|Ms|Mrs)\s+([A-Z][A-Za-z.\-]+(?:\s+[A-Z][A-Za-z.\-]+)*)")


class AriesSource(Source):
    name = "aries"
    rate_limit = 3.0

    def __init__(self, client: HttpClient):
        super().__init__(client)
        cfg = sources_config().get("sources", {}).get("aries", {})
        self.base = cfg.get("listing_url", "https://aries-dtp.ac.uk/studentships/")
        self.pages = int(cfg.get("pages", 6))
        self.funding_source = cfg.get("funding_source", "NERC ARIES")

    async def run(self) -> AsyncIterator[Studentship]:
        for page in range(1, self.pages + 1):
            url = self.base if page == 1 else self.base + f"page/{page}/"
            status, html = await self.client.fetch_text(url, rate=self.rate_limit)
            if status != 200:
                break
            tree = HTMLParser(html)
            articles = tree.css("article")
            if not articles:
                break
            for art in articles:
                s = _parse_card(art, url, self.funding_source)
                if s:
                    yield s

    # allow registry import shape


def _parse_card(art, listing_url: str, funding_source: str) -> Studentship | None:
    h3 = art.css_first("h3")
    h4 = art.css_first("h4")
    if not h3:
        return None
    title = h3.text(strip=True)
    if not title:
        return None
    university = (h4.text(strip=True).split(",")[0] if h4 else "").strip() or "ARIES DTP partner"
    # primary supervisor: first "Professor/Dr <Name>" in the <p> text.
    supervisor_name = None
    p = art.css_first("p")
    if p:
        m = _SUPERVISOR_RE.search(p.text(separator=" "))
        if m:
            supervisor_name = f"{m.group(1)} {m.group(2)}".strip()
    # detail link
    project_url = listing_url
    a = art.css_first("a.button.outline") or art.css_first("a")
    if a:
        href = absolute(listing_url, a.attributes.get("href", ""))
        if href:
            project_url = href
    return Studentship(
        title=title,
        university_name=university,
        country="England",  # ARIES covers East of England
        project_url=project_url,
        source="aries",
        supervisor_name=supervisor_name,
        funding_status="Fully funded (NERC studentship)",
        funding_source=funding_source,
        disciplines=(),
        raw={"listing_url": listing_url},
    )