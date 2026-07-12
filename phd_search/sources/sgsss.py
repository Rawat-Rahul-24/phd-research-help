"""SGSSS (Scottish Graduate School of Social Science) ESRC DTP source.

Static HTML table of current opportunities. Gives supervisor name + email + project
title directly in the listing — the richest source for supervisor contact info.
Institution is inferred from the supervisor email domain. The application deadline is
global on the page (extracted heuristically); interview dates are per-row.
"""
from __future__ import annotations

import re
from collections.abc import AsyncIterator

from selectolax.parser import HTMLParser

from ..config import sources_config
from ..core.http_client import HttpClient
from ..core.models import Studentship
from .base import Source

# Scottish university email domains -> institution name.
EMAIL_DOMAIN_TO_UNI = {
    "ed.ac.uk": "University of Edinburgh",
    "strath.ac.uk": "University of Strathclyde",
    "dundee.ac.uk": "University of Dundee",
    "gla.ac.uk": "University of Glasgow",
    "st-andrews.ac.uk": "University of St Andrews",
    "stir.ac.uk": "University of Stirling",
    "hw.ac.uk": "Heriot-Watt University",
    "napier.ac.uk": "Edinburgh Napier University",
    "gcal.ac.uk": "Glasgow Caledonian University",
    "gcu.ac.uk": "Glasgow Caledonian University",
    "rgu.ac.uk": "Robert Gordon University",
    "abertay.ac.uk": "Abertay University",
    "qmu.ac.uk": "Queen Margaret University",
    "uhi.ac.uk": "University of the Highlands and Islands",
    "st-andrews.com": "University of St Andrews",
}


class SgsssSource(Source):
    name = "sgsss"
    rate_limit = 4.0

    def __init__(self, client: HttpClient):
        super().__init__(client)
        cfg = sources_config().get("sources", {}).get("sgsss", {})
        self.url = cfg.get("opportunities_url", "https://www.sgsss.ac.uk/studentships/current-opportunities/")
        self.funding_source = cfg.get("funding_source", "ESRC SGSSS")

    async def run(self) -> AsyncIterator[Studentship]:
        status, html = await self.client.fetch_text(self.url, rate=self.rate_limit)
        if status != 200:
            return
        deadline = _find_global_deadline(html)
        tree = HTMLParser(html)
        table = tree.css_first("table")
        if not table:
            return
        rows = table.css("tr")
        for r in rows[1:]:  # skip header row
            cells = r.css("td")
            if len(cells) < 3:
                continue
            supervisor_name = cells[0].text(strip=True)
            email = _mail_to(cells[1]) or _mail_to(cells[0])
            title = cells[2].text(strip=True)
            if not title or not supervisor_name:
                continue
            interview_shortlisting = cells[3].text(strip=True) if len(cells) > 3 else None
            interview_date = cells[4].text(strip=True) if len(cells) > 4 else None
            university = _uni_from_email(email)
            yield Studentship(
                title=title,
                university_name=university or "Scottish university (SGSSS)",
                country="Scotland",
                project_url=self.url,
                source=self.name,
                supervisor_name=supervisor_name,
                supervisor_email=email,
                funding_status="Fully funded (ESRC studentship)",
                funding_source=self.funding_source,
                deadline=deadline,
                disciplines=(),  # classifier infers from title at upsert
                raw={
                    "interview_shortlisting": interview_shortlisting,
                    "interview_date": interview_date,
                    "supervisor_email": email,
                    "inferred_university": university,
                },
            )


def _mail_to(cell) -> str | None:
    a = cell.css_first("a[href^='mailto:']")
    if a:
        href = a.attributes.get("href", "")
        return href.replace("mailto:", "").strip().split("?")[0]
    # fall back to bare text if it looks like an email
    txt = cell.text(strip=True)
    return txt if "@" in txt else None


def _uni_from_email(email: str | None) -> str | None:
    if not email or "@" not in email:
        return None
    domain = email.split("@")[-1].lower()
    return EMAIL_DOMAIN_TO_UNI.get(domain)


_DEADLINE_RE = re.compile(
    r"(?i)(?:deadline|closing date|applications close|apply by)[^0-9]{0,30}"
    r"(\d{1,2}\s+[A-Z][a-z]{2,8}\s+20\d{2})"
)


def _find_global_deadline(html: str) -> str | None:
    m = _DEADLINE_RE.search(html)
    return m.group(1) if m else None