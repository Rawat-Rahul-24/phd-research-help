"""GW4+ NERC DTP (Exeter/Bristol/Bath) source — best-effort.

The Exeter funding page links out to project pages on partner sites. We harvest
project-like links (long descriptive anchor text pointing to a partner-university
funding/project page). Funding source = NERC GW4+. Yields 0 if no project links match.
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
    "www.exeter.ac.uk": "University of Exeter",
    "exeter.ac.uk": "University of Exeter",
    "www.bristol.ac.uk": "University of Bristol",
    "bristol.ac.uk": "University of Bristol",
    "www.bath.ac.uk": "University of Bath",
    "bath.ac.uk": "University of Bath",
}
MIN_TITLE_LEN = 30


class Gw4Source(Source):
    name = "gw4"
    rate_limit = 3.0

    def __init__(self, client: HttpClient):
        super().__init__(client)
        cfg = sources_config().get("sources", {}).get("gw4", {})
        self.url = cfg.get("url", "https://www.exeter.ac.uk/study/pg-research/funding/phdfunding/fundedcentres/gw4/")
        self.funding_source = cfg.get("funding_source", "NERC GW4+")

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
                continue
            full = absolute(self.url, href)
            if full in seen or "/study/pg-research/" in full and "funding" not in full:
                continue
            seen.add(full)
            yield Studentship(
                title=text,
                university_name=HOST_TO_UNI[host],
                country="England",
                project_url=full,
                source=self.name,
                funding_status="Fully funded (NERC studentship)",
                funding_source=self.funding_source,
                disciplines=(),
                raw={"listing_url": self.url},
            )