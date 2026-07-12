"""WRDTP (White Rose ESRC DTP) source.

The collaborative-awards page links out to project pages on partner-university sites
(Leeds, Sheffield, Hull, York, plus some on jobs.ac.uk). Anchor text is the project title.
We extract those external project links; ones on jobs.ac.uk are left to the jobs.ac.uk
source (dedupe will reconcile). Supervisor/deadline are on the partner detail pages.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from urllib.parse import urlparse

from selectolax.parser import HTMLParser

from ..config import sources_config
from ..core.http_client import HttpClient, absolute
from ..core.models import Studentship
from .base import Source

HOST_TO_UNI = {
    "phd.leeds.ac.uk": "University of Leeds",
    "www.leeds.ac.uk": "University of Leeds",
    "sheffield.ac.uk": "University of Sheffield",
    "www.sheffield.ac.uk": "University of Sheffield",
    "www.hull.ac.uk": "University of Hull",
    "hull.ac.uk": "University of Hull",
    "www.york.ac.uk": "University of York",
    "york.ac.uk": "University of York",
    "www.bradford.ac.uk": "University of Bradford",
    "bradford.ac.uk": "University of Bradford",
}

# Anchor-text length threshold to distinguish project links from nav links.
MIN_TITLE_LEN = 30


class WrdtpSource(Source):
    name = "wrdtp"
    rate_limit = 3.0

    def __init__(self, client: HttpClient):
        super().__init__(client)
        cfg = sources_config().get("sources", {}).get("wrdtp", {})
        self.url = cfg.get("url", "https://wrdtp.ac.uk/wrdtp-collaborative-awards/")
        self.funding_source = cfg.get("funding_source", "ESRC WRDTP")

    async def run(self) -> AsyncIterator[Studentship]:
        status, html = await self.client.fetch_text(self.url, rate=self.rate_limit)
        if status != 200:
            return
        tree = HTMLParser(html)
        seen: set[str] = set()
        for a in tree.css("a"):
            href = a.attributes.get("href", "") or ""
            text = a.text(strip=True)
            if not href or len(text) < MIN_TITLE_LEN:
                continue
            host = urlparse(href).netloc.lower()
            if host not in HOST_TO_UNI:
                continue  # skip jobs.ac.uk etc. (covered elsewhere / not a partner page)
            full = absolute(self.url, href)
            if full in seen:
                continue
            seen.add(full)
            # skip pagination/nav fragments
            if any(seg in full for seg in ("/page/", "/information-for-award", "/studentships/eligibility")):
                continue
            yield Studentship(
                title=text,
                university_name=HOST_TO_UNI[host],
                country="England",
                project_url=full,
                source=self.name,
                funding_status="Fully funded (ESRC studentship)",
                funding_source=self.funding_source,
                disciplines=(),
                raw={"listing_url": self.url},
            )