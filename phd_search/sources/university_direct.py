"""Per-university direct scraper for institutions behind bot protection (NINE DTP partners).

NINE DTP (Northern Ireland + NE England) publishes no central project list, so we scrape
the partner universities directly. Their pages return 403 to plain httpx, so this source
uses a headless Chromium (:mod:`phd_search.core.browser`).

Driven by ``config/universities_seed.yaml`` ``direct_scrape`` entries. Each entry names a
``parser`` (``qub`` or ``ulster``), a listing ``url``, an optional ``listing_pattern`` regex
for project hrefs, and a ``funding_source``.

* **qub** — Queen's ``phd-opportunities`` listing (49 projects); each detail page exposes a
  deadline, a "Funded" flag, and a named supervisor with email + research profile.
* **ulster** — Ulster's find-a-phd page is navigation-only (projects live behind a search on
  the PURE portal); best-effort, yields nothing if no project links are present.

Best-effort throughout: a browser launch failure, a 403, or a parse miss just ends the run
gracefully (the CLI logs it via run_log). Never raises into the scrape loop.
"""
from __future__ import annotations

import re
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any
from urllib.parse import urljoin

from selectolax.parser import HTMLParser

from ..config import universities_seed
from ..core.browser import BrowserError, BrowserSession
from ..core.classifier import classify
from ..core.llm import llm_client
from ..core.llm_extract import extract_studentship
from ..core.models import Studentship
from .base import Source
from .hei_generic import _extract_clean_text

# "Supervisor  Dr Laura Boyle  More Information  laura.boyle@qub.ac.uk  Research Profile"
# QUB detail pages render the summary as flat text:
#   "Supervisor Dr Nick Birse Research Profile Mode of Study Full-time: 4 Funding Body ..."
# The words after the name (Research Profile / Mode of Study / More Information) are LABELS,
# not part of the name. The negative lookahead stops the name at the first label word.
_QUB_LABELS = (
    "More", "Information", "Research", "Profile", "Mode", "Study", "Funding",
    "Body", "Apply", "Email", "Tel", "Phone", "Web", "Project", "Summary",
    "Full", "Part", "Open", "Closing", "Start", "Date",
)
_QUB_SUP_RE = re.compile(
    r"Supervisor\s+("
    r"(?:Professor|Prof|Dr|Ms|Mr|Mrs|Miss)\.?\s+[A-Z][A-Za-z.'\-]+"
    r"(?:\s+(?!" + "|".join(_QUB_LABELS) + r"\b)[A-Z][A-Za-z.'\-]+){0,2}"
    r")"
)
# Date with optional ordinal ("31st August 2026", "2 January 2026").
_DATE_RE = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\s+(\d{4})")
_MAILTO_RE = re.compile(r"mailto:([^\"'>?\s]+)", re.IGNORECASE)


class UniversityDirectSource(Source):
    name = "uni-direct"
    rate_limit = 3.0

    def __init__(self, client):  # noqa: ANN001  (base signature; client unused here)
        super().__init__(client)
        # The HttpClient isn't usable for these 403-ing sites; we use BrowserSession instead.
        self._entries = [
            (u["name"], u.get("country", "Northern Ireland"), u.get("direct_scrape") or {})
            for u in universities_seed().get("universities", [])
            if u.get("direct_scrape")
        ]
        self._llm_client = llm_client()

    async def run(self) -> AsyncIterator[Studentship]:
        for uni_name, country, cfg in self._entries:
            parser = cfg.get("parser", "")
            try:
                async with BrowserSession() as browser:
                    try:
                        if parser == "qub":
                            async for s in self._qub(browser, uni_name, country, cfg):
                                yield s
                        elif parser == "llm":
                            async for s in self._llm(browser, uni_name, country, cfg):
                                yield s
                        elif parser == "ulster":
                            async for s in self._ulster(browser, uni_name, country, cfg):
                                yield s
                        else:
                            async for s in self._generic(browser, uni_name, country, cfg):
                                yield s
                    finally:
                        self.fetches += browser.fetches
            except BrowserError as e:
                print(f"[uni-direct] {uni_name}: browser unavailable/blocked — {e}")
                continue

    async def _qub(self, browser, uni_name, country, cfg) -> AsyncIterator[Studentship]:
        listing_url = cfg.get("url", "https://www.qub.ac.uk/courses/postgraduate-research/phd-opportunities/")
        pattern = re.compile(cfg.get("listing_pattern", r"^/courses/postgraduate-research/phd-opportunities/[^/?#]+\.html$"))
        funding_source = cfg.get("funding_source", "QUB PhD opportunity (check funding)")
        try:
            _, html = await browser.fetch(listing_url, retries=1)
        except BrowserError:
            return
        tree = HTMLParser(html)
        links: list[tuple[str, str]] = []
        seen: set[str] = set()
        for a in tree.css("a"):
            href = a.attributes.get("href", "") or ""
            text = (a.text(strip=True) or "").strip()
            if pattern.match(href) and len(text) > 15 and href not in seen:
                seen.add(href)
                links.append((text, urljoin(listing_url, href)))
        for title, url in links:
            try:
                _, dhtml = await browser.fetch(url, retries=1)
            except BrowserError:
                continue
            yield _parse_qub_detail(title, url, dhtml, uni_name, country, funding_source)

    async def _ulster(self, browser, uni_name, country, cfg) -> AsyncIterator[Studentship]:
        url = cfg.get("url", "https://www.ulster.ac.uk/doctoralcollege/find-a-phd")
        funding_source = cfg.get("funding_source", "Ulster PhD opportunity (check funding)")
        try:
            _, html = await browser.fetch(url, retries=1)
        except BrowserError:
            return
        tree = HTMLParser(html)
        # Ulster's find-a-phd page is navigation-only — projects live behind a PURE portal
        # search, not on this page. The nav links here ("Study", "Global", "Staff", ...) are
        # NOT projects. Only yield a link if it reads like an actual project: a PhD/doctoral
        # keyword in the text AND an href into a pure/research/project detail path. Otherwise
        # yield nothing — graceful, per plan.
        seen: set[str] = set()
        for a in tree.css("a"):
            href = a.attributes.get("href", "") or ""
            text = (a.text(strip=True) or "").strip()
            if not href or not text or href in seen:
                continue
            low = text.lower()
            looks_like_project = (
                any(kw in low for kw in ("phd", "doctoral", "studentship", "ph.d"))
                and bool(re.search(r"(pure|research|project|/phd[-/])", href, re.IGNORECASE))
            )
            if not looks_like_project:
                continue
            seen.add(href)
            yield Studentship(
                title=text,
                university_name=uni_name,
                country=country,
                project_url=urljoin(url, href),
                source=self.name,
                funding_source=funding_source,
                disciplines=(),
                raw={"listing_url": url},
            )

    async def _generic(self, browser, uni_name, country, cfg) -> AsyncIterator[Studentship]:
        url = cfg.get("url", "")
        if not url:
            return
        funding_source = cfg.get("funding_source")
        try:
            _, html = await browser.fetch(url, retries=1)
        except BrowserError:
            return
        tree = HTMLParser(html)
        css = cfg.get("listing_css")
        nodes = tree.css(css) if css else tree.css("a")
        seen: set[str] = set()
        for a in nodes:
            href = a.attributes.get("href", "") or ""
            text = (a.text(strip=True) or "").strip()
            if href and text and len(text) > 15 and href not in seen:
                seen.add(href)
                yield Studentship(
                    title=text,
                    university_name=uni_name,
                    country=country,
                    project_url=urljoin(url, href),
                    source=self.name,
                    funding_source=funding_source,
                    disciplines=(),
                    raw={"listing_url": url},
                )

    async def _llm(self, browser, uni_name, country, cfg) -> AsyncIterator[Studentship]:
        """Generic LLM-powered parser: heuristic link discovery + LLM detail extraction."""
        if self._llm_client is None:
            print(f"[uni-direct] {uni_name}: parser=llm but no LLM configured; skipping")
            return

        url = cfg.get("url", "")
        if not url:
            return
        funding_source = cfg.get("funding_source")
        pattern = re.compile(cfg["listing_pattern"]) if cfg.get("listing_pattern") else None
        listing_css = cfg.get("listing_css")
        max_links = int(cfg.get("llm_max_pages", 50))

        try:
            _, html = await browser.fetch(url, retries=1)
        except BrowserError:
            return
        tree = HTMLParser(html)
        nodes = tree.css(listing_css) if listing_css else tree.css("a")
        seen: set[str] = set()
        links: list[tuple[str, str]] = []
        for a in nodes:
            href = a.attributes.get("href", "") or ""
            text = (a.text(strip=True) or "").strip()
            if not href or not text or len(text) <= 15 or href in seen:
                continue
            low_href = href.lower()
            if not any(k in low_href for k in ("phd", "doctoral", "studentship", "project", "opportunity")):
                continue
            if pattern and not pattern.match(href):
                continue
            seen.add(href)
            links.append((text, urljoin(url, href)))
            if len(links) >= max_links:
                break

        print(f"[uni-direct] {uni_name}: {len(links)} detail pages to extract via LLM")
        for title, project_url in links:
            try:
                _, dhtml = await browser.fetch(project_url, retries=1)
            except BrowserError:
                continue
            s = await self._parse_llm_detail(project_url, dhtml, uni_name, country, funding_source, title)
            if s is not None:
                yield s

    async def _parse_llm_detail(
        self, url: str, html: str, uni_name: str, country: str, funding_source: str | None, listing_title: str
    ) -> Studentship | None:
        tree = HTMLParser(html)
        page_title = _extract_title(tree) or listing_title
        if not page_title or len(page_title) < 10:
            return None
        body_text = _extract_clean_text(tree)
        try:
            result = await extract_studentship(self._llm_client, body_text, url, uni_name, country)
        except Exception as e:  # noqa: BLE001
            print(f"[uni-direct] LLM extraction failed for {url}: {e}")
            return None

        title = _coalesce(_as_str(result.get("title")), page_title)
        description = _as_str(result.get("description")) or body_text[:2000]
        deadline = _as_str(result.get("deadline"))
        funding_status = _as_str(result.get("funding_status"))
        funding_amount = _as_str(result.get("funding_amount"))
        supervisor_name = _as_str(result.get("supervisor_name"))
        supervisor_email = _clean_email(result.get("supervisor_email"))
        apply_url = _resolve_url(url, result.get("apply_url"))
        disciplines = _classify_for_llm(f"{title}\n{description}", result.get("disciplines"))

        return Studentship(
            title=title.strip(),
            university_name=uni_name,
            country=country,
            project_url=url,
            source=self.name,
            supervisor_name=supervisor_name,
            supervisor_email=supervisor_email,
            apply_url=apply_url,
            funding_status=funding_status,
            funding_source=funding_source,
            funding_amount=funding_amount,
            deadline=deadline,
            disciplines=disciplines,
            raw={
                "description": description,
                "listing_url": url,
                "llm_extracted": True,
            },
        )


def _extract_title(tree: HTMLParser) -> str | None:
    h1 = tree.css_first("h1")
    if h1 is not None:
        text = h1.text(strip=True)
        if text:
            return text
    title = tree.css_first("title")
    if title is not None:
        text = title.text(strip=True)
        if text and " - " in text:
            text = text.split(" - ")[0]
        if text:
            return text
    return None


def _classify_for_llm(text: str, priors: Any) -> tuple[str, ...]:
    fields = _as_list(priors)
    return tuple(n for n, _ in classify(text, prior_fields=fields))


def _coalesce(llm_value: str | None, fallback: str | None) -> str | None:
    if llm_value is None or not llm_value.strip():
        return fallback
    return llm_value


def _as_str(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return []


def _resolve_url(base_url: str, href: Any) -> str | None:
    if not href:
        return None
    href = str(href).strip()
    if not href:
        return None
    if href.startswith("#") or href.lower().startswith(("javascript:", "mailto:", "tel:")):
        return None
    return urljoin(base_url, href)


def _clean_email(value: Any) -> str | None:
    if not value:
        return None
    addr = str(value).strip()
    m = re.search(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", addr)
    if not m:
        return None
    return m.group(0)


def _surname_of(name: str | None) -> str | None:
    """Last token of a titled supervisor name (handles particles/apostrophes/hyphens)."""
    if not name:
        return None
    parts = name.strip().split()
    # Drop a leading title (Dr/Prof/Professor/...).
    titles = {"professor", "prof", "dr", "ms", "mr", "mrs", "miss"}
    while parts and parts[0].lower().rstrip(".") in titles:
        parts = parts[1:]
    if not parts:
        return None
    return parts[-1]


def _parse_qub_detail(title, url, html, uni_name, country, funding_source) -> Studentship:
    tree = HTMLParser(html)
    body_text = tree.body.text(separator=" ", strip=True) if tree.body else ""

    # Deadline: a date immediately after "Application Deadline"/"Deadline"/"Closing date".
    # Capture a short window, but stop before the next label ("Start Date", "Mode of Study",
    # "Funding Body", ...) so we never pick up the *start* date as the deadline. Reject windows
    # that say "None specified"/"Open"/"Rolling" — those genuinely have no fixed deadline.
    deadline = None
    stop_labels = r"(?:Start\s+Date|Mode\s+of\s+Study|Funding|Project|Course|Subject|Apply|Register|None|Open|Rolling)"
    for m in re.finditer(
        r"(?:Application\s+)?(?:Deadline|Closing\s+date)\s*[:\-]?\s*(.{0,40})",
        body_text, re.IGNORECASE,
    ):
        window = m.group(1)
        low = window.lower()
        if "none specified" in low or "open until" in low or "rolling" in low:
            continue
        # Cut the window at the first stop-label so a later Start Date can't be matched.
        cut = re.search(stop_labels, low, re.IGNORECASE)
        if cut:
            window = window[: cut.start()]
        dm = _DATE_RE.search(window)
        if dm:
            day, month, year = dm.group(1), dm.group(2), dm.group(3)
            try:
                deadline = datetime.strptime(f"{day} {month} {year}", "%d %B %Y").date().isoformat()
            except ValueError:
                try:
                    deadline = datetime.strptime(f"{day} {month} {year}", "%d %b %Y").date().isoformat()
                except ValueError:
                    deadline = f"{day} {month} {year}"
            break

    # Funding status: "Funded" appears as a labelled value in the project summary.
    funding_status = None
    if re.search(r"\bFunded\b", body_text):
        funding_status = "Funded"
    if re.search(r"\bSelf[- ]fund", body_text, re.IGNORECASE):
        funding_status = funding_status or "Self-funded"

    # Supervisor: a titled name after the "Supervisor" label, plus a nearby mailto.
    supervisor_name = None
    sm = _QUB_SUP_RE.search(body_text)
    if sm:
        supervisor_name = sm.group(1).strip()
    emails = _MAILTO_RE.findall(html)
    supervisor_email = None
    for addr in emails:
        addr = addr.split("%20")[0]
        if "@" in addr and not any(g in addr.lower() for g in ("admission", "enquir", "office", "info@", "contact")):
            supervisor_email = addr
            break

    # Supervisor research profile link: an anchor labelled "research profile", or an
    # anchor whose text is the supervisor's surname, pointing to a staff/pure profile page.
    # QUB's own profiles live under qub.ac.uk; PURE profiles under pure.qub.ac.uk — both fine.
    profile_url = None
    surname = _surname_of(supervisor_name) if supervisor_name else None
    for a in tree.css("a"):
        href = a.attributes.get("href", "") or ""
        text = (a.text(strip=True) or "").strip()
        low = text.lower()
        if not href or not href.startswith("http"):
            continue
        if "research profile" in low:
            profile_url = href
            break
        if surname and surname.lower() in low and re.search(
            r"/(staff|people|persons?|profiles?|pure)/", href, re.IGNORECASE
        ):
            profile_url = href
            break

    return Studentship(
        title=title.strip(),
        university_name=uni_name,
        country=country,
        project_url=url,
        source="uni-direct",
        supervisor_name=supervisor_name,
        supervisor_email=supervisor_email,
        supervisor_profile_url=profile_url,
        funding_status=funding_status,
        funding_source=funding_source,
        deadline=deadline,
        disciplines=(),
        raw={"listing_kind": "qub-detail"},
    )