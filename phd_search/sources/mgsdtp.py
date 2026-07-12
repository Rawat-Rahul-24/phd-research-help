"""MGS DTP (Midlands Graduate School, ESRC) source — best-effort.

The collaborative-andjoint page links to partner-university project pages and some PDFs.
We harvest project-like links and download any linked PDFs to extract title/supervisor.
Funding source = ESRC MGS DTP. Best-effort: yields whatever it can find.
"""
from __future__ import annotations

import re
from collections.abc import AsyncIterator
from urllib.parse import urlparse

from selectolax.parser import HTMLParser

from ..config import sources_config
from ..core.http_client import HttpClient, absolute
from ..core.models import Studentship
from .base import Source

HOST_TO_UNI = {
    "warwick.ac.uk": "University of Warwick",
    "www.warwick.ac.uk": "University of Warwick",
    "www.birmingham.ac.uk": "University of Birmingham",
    "birmingham.ac.uk": "University of Birmingham",
    "www.nottingham.ac.uk": "University of Nottingham",
    "nottingham.ac.uk": "University of Nottingham",
    "www.lboro.ac.uk": "Loughborough University",
    "lboro.ac.uk": "Loughborough University",
    "www.aston.ac.uk": "Aston University",
    "aston.ac.uk": "Aston University",
    "www.le.ac.uk": "University of Leicester",
    "le.ac.uk": "University of Leicester",
    "www.leicester.ac.uk": "University of Leicester",
}
MIN_TITLE_LEN = 30
_SUPERVISOR_RE = re.compile(r"(Professor|Dr|Prof)\s+([A-Z][A-Za-z.\-]+(?:\s+[A-Z][A-Za-z.\-]+)*)")


class MgsDtpSource(Source):
    name = "mgsdtp"
    rate_limit = 3.0

    def __init__(self, client: HttpClient):
        super().__init__(client)
        cfg = sources_config().get("sources", {}).get("mgsdtp", {})
        self.url = cfg.get("index_url", "https://warwick.ac.uk/fac/cross_fac/mgsdtp/collaborativeandjoint/")
        self.funding_source = cfg.get("funding_source", "ESRC MGS DTP")

    async def run(self) -> AsyncIterator[Studentship]:
        status, html = await self.client.fetch_text(self.url, rate=self.rate_limit)
        if status != 200:
            return
        tree = HTMLParser(html)
        seen: set[str] = set()
        for a in tree.css("a"):
            href = a.attributes.get("href", "") or ""
            text = a.text(strip=True)
            if not href:
                continue
            full = absolute(self.url, href)
            if full in seen:
                continue
            host = urlparse(full).netloc.lower()
            if host in HOST_TO_UNI and len(text) >= MIN_TITLE_LEN:
                seen.add(full)
                yield Studentship(
                    title=text,
                    university_name=HOST_TO_UNI[host],
                    country="England",
                    project_url=full,
                    source=self.name,
                    funding_status="Fully funded (ESRC studentship)",
                    funding_source=self.funding_source,
                    disciplines=(),
                    raw={"listing_url": self.url, "kind": "html"},
                )
            elif full.lower().endswith(".pdf"):
                seen.add(full)
                async for s in self._from_pdf(full):
                    yield s

    async def _from_pdf(self, url: str) -> AsyncIterator[Studentship]:
        try:
            status, content = await self.client.fetch_bytes(url, rate=self.rate_limit)
        except Exception:
            return
        if status != 200:
            return
        try:
            import io

            import pdfplumber

            text = ""
            with pdfplumber.open(io.BytesIO(content)) as pdf:
                for page in pdf.pages[:3]:
                    text += (page.extract_text() or "") + "\n"
        except Exception:
            return
        # Heuristic: first non-empty line is often the title; look for a supervisor.
        title = (text.strip().splitlines()[0][:200] if text.strip() else "").strip()
        supervisor_name = None
        m = _SUPERVISOR_RE.search(text)
        if m:
            supervisor_name = f"{m.group(1)} {m.group(2)}".strip()
        if not title:
            return
        yield Studentship(
            title=title,
            university_name="MGS DTP partner",
            country="England",
            project_url=url,
            source=self.name,
            supervisor_name=supervisor_name,
            funding_status="Fully funded (ESRC studentship)",
            funding_source=self.funding_source,
            disciplines=(),
            raw={"kind": "pdf", "text": text[:1500]},
        )