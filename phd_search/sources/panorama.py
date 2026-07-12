"""Panorama NERC DTP (Leeds-led) source.

Same WordPress-style project listing as ARIES (article cards). Best-effort: the site
returns 403 to plain HTTP clients (Cloudflare); when that happens this source yields
nothing and the run continues. A Playwright-based fetch could be wired in later.
"""
from __future__ import annotations

from collections.abc import AsyncIterator

from selectolax.parser import HTMLParser

from ..config import sources_config
from ..core.http_client import HttpClient
from ..core.models import Studentship
from .aries import _parse_card  # reuse the ARIES WordPress card parser
from .base import Source


class PanoramaSource(Source):
    name = "panorama"
    rate_limit = 3.0

    def __init__(self, client: HttpClient):
        super().__init__(client)
        cfg = sources_config().get("sources", {}).get("panorama", {})
        self.base = cfg.get("url", "https://panorama-dtp.ac.uk/research/")
        self.funding_source = cfg.get("funding_source", "NERC Panorama")

    async def run(self) -> AsyncIterator[Studentship]:
        status, html = await self.client.fetch_text(self.base, rate=self.rate_limit)
        if status != 200:
            # Cloudflare 403 is expected here; nothing to yield.
            return
        tree = HTMLParser(html)
        for art in tree.css("article"):
            s = _parse_card(art, self.base, self.funding_source)
            if s:
                # Panorama covers Leeds/York (England); fix the source field.
                s = Studentship(
                    title=s.title, university_name=s.university_name, country="England",
                    project_url=s.project_url, source=self.name, supervisor_name=s.supervisor_name,
                    funding_status=s.funding_status, funding_source=self.funding_source,
                    disciplines=(), raw={"listing_url": self.base},
                )
                yield s