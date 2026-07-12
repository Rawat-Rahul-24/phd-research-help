"""Generic per-HEI scraper for arbitrary university PhD opportunity pages.

This source crawls a configured list of Higher Education Institutions (HEIs),
discovers project links from each HEI's listing page using unstructured text
heuristics (no site-specific selectors required), fetches each project detail page,
and extracts fields using a mix of generic heuristics and optional per-HEI
selector overrides.

Design goals:
  * Coverage first — no manual HTML inspection is required for discovery.
  * Precision second — optional CSS selectors can improve extraction for HEIs
    where the generic heuristics are too noisy.
  * Polite by default — robots.txt, per-domain rate limits, and a configurable
    cap on detail pages per HEI.
"""
from __future__ import annotations

import re
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any, TypeVar
from urllib.parse import urljoin, urlparse

from selectolax.parser import HTMLParser

from ..config import enabled_countries, sources_config
from ..core.browser import BrowserError, BrowserSession
from ..core.classifier import classify
from ..core.http_client import HttpClient
from ..core.llm import llm_client
from ..core.llm_extract import extract_studentship
from ..core.log import log_error, log_warning
from ..core.models import Studentship
from ..core.robots import can_fetch
from .base import Source

T = TypeVar("T")

# Anchor text / href tokens that suggest a link points to a PhD/project advert.
_PHD_TOKENS = {
    "phd", "ph.d", "doctoral", "doctorate", "studentship", "studentships",
    "research project", "research opportunity", "funded project", "graduate project",
    "postgraduate research", "pg research", "mphil", "mres", "phd project",
}

# Href path fragments that often indicate a project detail page.
_PROJECT_PATH_HINTS = {
    "/phd", "phd", "project", "studentship", "doctoral", "opportunity",
    "research-project", "researchproject", "postgraduate-research",
    "pgr", "graduate-school", "findaphd", "find-a-phd",
}

# Boilerplate tags/classes to remove before extracting body text.
_BOILERPLATE_TAGS = {
    "nav", "footer", "header", "aside", "script", "style", "noscript", "form",
    "iframe", "embed", "object", "svg", "canvas", "dialog", "menu",
}

_BOILERPLATE_CLASSES = (
    "cookie", "cookie-banner", "gdpr", "consent", "site-header", "site-footer",
    "navigation", "main-nav", "mobile-nav", "breadcrumb", "breadcrumbs",
    "sidebar", "widget", "widgets", "social", "share", "newsletter", "subscribe",
    "advertisement", "ad", "popup", "modal", "overlay", "banner", "notice",
    "alert", "announcement", "skip-link", "sr-only", "visually-hidden",
    "comments", "comment", "related-links", "quick-links", "useful-links",
    "footer-menu", "top-bar", "masthead", "search", "search-form", "login",
    "register", "account", "language-switcher", "translate",
)

# Date extraction patterns, from strict ISO to common UK prose forms.
_DATE_PATTERNS = [
    (re.compile(r"(\d{4}-\d{2}-\d{2})"), "%Y-%m-%d"),
    (re.compile(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})"), "%d/%m/%Y"),
    (re.compile(r"(\d{1,2})(?:st|nd|rd|th)?\s+(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{4})", re.IGNORECASE), "%d %B %Y"),
    (re.compile(r"(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{4})", re.IGNORECASE), "%d %b %Y"),
    (re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", re.IGNORECASE), "%B %d %Y"),

]

# Labels that introduce a deadline; used to window date search.
_DEADLINE_INTRO_RE = re.compile(
    r"(?:application\s+)?(?:deadline|closing\s+date|apply\s+by|apply\s+before|"
    r"submission\s+deadline|deadline\s+for\s+applications)"
    r"\s*[:\-]?\s*(.{0,80})",
    re.IGNORECASE,
)

# Funding signals.
_FUNDED_RE = re.compile(
    r"\b(?:fully\s+funded?|funded\s+studentship|funded\s+phd|funded\s+project|"
    r"studentship|scholarship|stipend|tuition\s+fee|home\s+fee|overseas\s+fee|"
    r"research\s+council|epsrc|esrc|ahrc|nerc|bbsrc|mrc|wellcome|"
    r"university\s+scholarship|school\s+scholarship)\b",
    re.IGNORECASE,
)
_SELF_FUNDED_RE = re.compile(
    r"\b(?:self[-\s]?funded?|self[-\s]?finance|unfunded|no\s+funding|"
    r"fee[-\s]?only| Bench\s+fee)\b",
    re.IGNORECASE,
)

# Stipend/amount extraction: "£17,000", "£17,000 - £19,000", "£17k", "stipend of £17,000".
_STIPEND_RE = re.compile(
    r"(?:stipend|salary|funding|award|value|support|fees?)\s*(?:of|up\s+to|worth)?\s*"
    r"[£$€]\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\s*[kK])?",
    re.IGNORECASE,
)
_FEE_AMOUNT_RE = re.compile(r"[£€]\s*(\d{1,3}(?:,\d{3})+)(?:\s*[kK])?")

# Supervisor name: titled person near a supervisor label or anywhere in text.
_TITLE_RE = re.compile(
    r"(?:Professor|Prof|Dr|Ms|Mr|Mrs|Miss)\.?\s+"
    r"[A-Z][A-Za-z.'\-]+(?:\s+[A-Z][A-Za-z.'\-]+){0,2}",
)
_SUPERVISOR_LABEL_RE = re.compile(
    r"(?:supervisor|supervisors|lead\s+supervisor|principal\s+supervisor|"
    r"primary\s+supervisor|academic\s+supervisor|named\s+supervisor)"
    r"\s*[:\-]?\s*(.{0,120})",
    re.IGNORECASE,
)

# Apply URL hints.
_APPLY_HINTS = {
    "apply", "application", "how to apply", "apply now", "apply online",
    "submit application", "application form", "apply here",
}

# Generic email extractor.
_EMAIL_RE = re.compile(
    r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b"
)

# Generic shared-mailbox rejection (mirrors supervisor_enrich._is_generic_mailbox).
_GENERIC_MAILBOX_ROOTS = (
    "admission", "enquir", "office", "admin", "postgrad", "postgraduate",
    "doctoral", "research-degree", "school", "college", "fees", "feeassess",
    "assessment", "finance", "registry", "clerk", "webteam", "web-team",
    "editor", "redaktor", "contact", "info", "support", "noreply", "no-reply",
    "secretary", "team", "pgr", "grad", "helpdesk", "degree", "award",
    "scholarship", "studentship", "studentships-office",
)

# Country inference from text when config country is missing or for sub-domain hints.
_CITY_COUNTRY_HINTS = {
    "edinburgh": "Scotland", "glasgow": "Scotland", "aberdeen": "Scotland",
    "dundee": "Scotland", "st andrews": "Scotland", "stirling": "Scotland",
    "belfast": "Northern Ireland", "coleraine": "Northern Ireland",
    "derry": "Northern Ireland", "londonderry": "Northern Ireland",
    "jordanstown": "Northern Ireland",
}


class HeiGenericSource(Source):
    name = "hei-generic"
    rate_limit = 3.0

    def __init__(self, client: HttpClient):
        super().__init__(client)
        cfg = sources_config().get("sources", {}).get(self.name, {})
        self.heis: list[dict] = list(cfg.get("heis", []))
        self.max_detail_pages = int(cfg.get("max_detail_pages_per_hei", 50))
        self.listing_fetch_timeout = float(cfg.get("listing_fetch_timeout_seconds", 30))
        self.detail_fetch_timeout = float(cfg.get("detail_fetch_timeout_seconds", 30))
        self._field_keywords: dict[str, list[str]] | None = None
        # Optional LLM extraction.
        self._llm_client = llm_client()
        self._llm_enabled_default = bool(cfg.get("llm_enabled", False))
        self._llm_max_pages = int(cfg.get("llm_max_pages_per_hei", self.max_detail_pages))

    async def run(self) -> AsyncIterator[Studentship]:
        allowed = set(enabled_countries())
        for hei in self.heis:
            if not hei.get("enabled", True):
                continue
            hei_name = hei.get("name", "Unknown HEI")
            country = hei.get("country", "")
            if country not in allowed:
                continue
            try:
                async for s in self._crawl_hei(hei):
                    yield s
            except Exception as e:  # noqa: BLE001
                log_error(
                    "hei-generic HEI crawl aborted",
                    context={"hei": hei_name, "listing_url": hei.get("listing_url", "")},
                    exc=e,
                )

    async def _crawl_hei(self, hei: dict) -> AsyncIterator[Studentship]:
        hei_name = hei.get("name", "Unknown HEI")
        listing_url = hei.get("listing_url", "")
        if not listing_url:
            return

        detail_urls = await self._discover_detail_urls(listing_url, hei)
        if not detail_urls:
            log_warning(
                "hei-generic: no project links found",
                context={"hei": hei_name, "listing_url": listing_url},
            )
            return

        llm_enabled = self._llm_enabled_for(hei)
        llm_used = 0
        for url in detail_urls:
            use_llm = llm_enabled and llm_used < self._llm_max_pages
            try:
                s = await self._parse_detail_page(url, hei, use_llm=use_llm)
            except Exception as e:  # noqa: BLE001
                log_error(
                    "hei-generic: skip detail page",
                    context={"hei": hei_name, "url": url, "use_llm": use_llm},
                    exc=e,
                )
                continue
            if use_llm:
                llm_used += 1
            if s is not None:
                yield s

    async def _discover_detail_urls(self, listing_url: str, hei: dict) -> list[str]:
        """Return absolute, de-duplicated detail-page URLs discovered on the listing page."""
        href_hints = [h.lower() for h in hei.get("href_hints", [])]
        listing_html = await self._fetch_html(listing_url)
        if not listing_html:
            return []

        tree = HTMLParser(listing_html)
        base_domain = urlparse(listing_url).netloc
        seen: set[str] = set()
        urls: list[str] = []

        for a in tree.css("a"):
            href = (a.attributes.get("href") or "").strip()
            text = (a.text(strip=True) or "").strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            absolute = urljoin(listing_url, href)
            parsed = urlparse(absolute)
            if parsed.netloc != base_domain:
                # Allow subdomains of the same HEI but reject external sites.
                if not parsed.netloc.endswith(base_domain.replace("www.", "")) and not base_domain.endswith(parsed.netloc.replace("www.", "")):
                    continue
            if not _looks_like_project_link(text, href, href_hints):
                continue
            if absolute in seen:
                continue
            seen.add(absolute)
            urls.append(absolute)
            if len(urls) >= self.max_detail_pages:
                break
        return urls

    def _llm_enabled_for(self, hei: dict) -> bool:
        if self._llm_client is None:
            return False
        return bool(hei.get("use_llm", self._llm_enabled_default))

    async def _parse_detail_page(
        self, url: str, hei: dict, *, use_llm: bool = False
    ) -> Studentship | None:
        hei_name = hei.get("name", "Unknown HEI")
        country = hei.get("country", "")
        html = await self._fetch_html(url)
        if not html:
            return None

        tree = HTMLParser(html)
        title = _extract_title(tree)
        if not title or len(title) < 10:
            # Probably not a project page; skip.
            return None

        body_text = _extract_clean_text(tree)
        raw_description = body_text[:4000]

        # Compose a rich text string for classification and heuristics.
        combined = f"{title}\n{body_text}"

        # If config omitted country, try to infer from the page text / city mentions.
        if not country:
            country = _infer_country(combined, url)

        deadline = _extract_deadline(combined)
        funding_status, funding_amount = _extract_funding(combined)
        supervisor_name, supervisor_email = _extract_supervisor(combined, tree)
        apply_url = _extract_apply_url(tree, url)
        disciplines: tuple[str, ...] = tuple(n for n, _ in _classify_for_hei(combined, hei))

        # Optional LLM extraction — may override or fill fields heuristics missed.
        llm_result: dict[str, Any] | None = None
        if use_llm and self._llm_client is not None:
            try:
                llm_result = await extract_studentship(
                    self._llm_client, body_text, url, hei_name, country
                )
            except Exception as e:  # noqa: BLE001
                log_error(
                    "hei-generic: LLM extraction failed",
                    context={"hei": hei_name, "url": url},
                    exc=e,
                )
                llm_result = None

        if llm_result:
            title = _coalesce(llm_result.get("title"), title)
            raw_description = _coalesce(
                _as_str(llm_result.get("description")), raw_description
            )
            combined = f"{title}\n{raw_description}"
            deadline = _coalesce(llm_result.get("deadline"), deadline)
            funding_status = _coalesce(llm_result.get("funding_status"), funding_status)
            funding_amount = _coalesce(llm_result.get("funding_amount"), funding_amount)
            supervisor_name = _coalesce(llm_result.get("supervisor_name"), supervisor_name)
            supervisor_email = _coalesce(
                _clean_email(llm_result.get("supervisor_email")), supervisor_email
            )
            llm_apply = _resolve_url(url, llm_result.get("apply_url"))
            apply_url = _coalesce(llm_apply, apply_url)
            llm_disciplines = _as_list(llm_result.get("disciplines"))
            if llm_disciplines:
                disciplines = tuple(n for n, _ in _classify_for_hei(combined, hei, prior_fields=llm_disciplines))

        # Optional selector overrides always win if provided.
        selectors = hei.get("detail_selectors") or {}
        if selectors:
            title = _select_text(tree, selectors.get("title")) or title
            raw_description = _select_text(tree, selectors.get("description")) or raw_description
            deadline = _select_text(tree, selectors.get("deadline")) or deadline
            funding_amount = _select_text(tree, selectors.get("funding_amount")) or funding_amount
            supervisor_name = _select_text(tree, selectors.get("supervisor")) or supervisor_name
            apply_url_sel = _select_href(tree, selectors.get("apply_url"), url)
            if apply_url_sel:
                apply_url = apply_url_sel

        funding_source = hei.get("funding_source")

        return Studentship(
            title=title.strip(),
            university_name=hei_name,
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
                "description": raw_description,
                "listing_url": hei.get("listing_url", ""),
                "discovered_keywords": list(disciplines),
                "llm_extracted": bool(llm_result),
            },
        )

    async def _fetch_html(self, url: str) -> str | None:
        """Fetch HTML with httpx, falling back to a headless browser on 403/blocks."""
        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        if not can_fetch(base, parsed.path):
            log_warning(
                "hei-generic: robots.txt disallows fetch",
                context={"url": url},
            )
            return None

        # Try httpx first.
        if self.client is not None:
            try:
                status, html = await self.client.fetch_text(url, rate=self.rate_limit)
                self.fetches += 1
                if status == 200 and html:
                    return html
            except Exception as e:  # noqa: BLE001
                log_error(
                    "hei-generic: httpx fetch failed",
                    context={"url": url},
                    exc=e,
                )

        # Fall back to Playwright for bot-protected sites.
        try:
            async with BrowserSession() as browser:
                _, html = await browser.fetch(url, wait_until="domcontentloaded", retries=1)
                self.fetches += 1
                return html
        except BrowserError as e:
            log_error(
                "hei-generic: browser fetch failed",
                context={"url": url},
                exc=e,
            )
            return None


def _looks_like_project_link(text: str, href: str, href_hints: list[str]) -> bool:
    low_text = text.lower()
    low_href = href.lower()

    # If user provided href hints, require at least one match.
    if href_hints and not any(h in low_href for h in href_hints):
        return False

    # Anchor text heuristic.
    text_score = any(token in low_text for token in _PHD_TOKENS)

    # Href heuristic.
    href_score = any(hint in low_href for hint in _PROJECT_PATH_HINTS)

    # Reject obvious navigation/non-content links.
    nav_tokens = {"home", "about", "contact", "news", "events", "staff", "students",
                  "research", "study", "course", "courses", "department", "school"}
    if text in nav_tokens and not href_score:
        return False

    return text_score or href_score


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
            # Often "Title - University Name"; keep the title part.
            text = text.split(" - ")[0]
        if text:
            return text
    return None


def _extract_clean_text(tree: HTMLParser) -> str:
    """Return visible page text with boilerplate removed."""
    if tree.body is None:
        return ""

    # Clone so we can mutate without affecting other extractions.
    body = HTMLParser(tree.body.html).body
    if body is None:
        return ""

    # Drop entire boilerplate tags.
    for tag in _BOILERPLATE_TAGS:
        for node in body.css(tag):
            node.remove()

    # Drop nodes whose class or id contains boilerplate tokens.
    for node in body.css("*"):
        cls = (node.attributes.get("class") or "").lower()
        node_id = (node.attributes.get("id") or "").lower()
        if any(token in cls or token in node_id for token in _BOILERPLATE_CLASSES):
            node.remove()

    text = body.text(separator="\n", strip=True) or ""
    # Collapse excessive whitespace.
    return re.sub(r"\n{3,}", "\n\n", text)


def _extract_deadline(text: str) -> str | None:
    """Best-effort ISO-date extraction from deadline-labelled context."""
    # Normalise common ordinal suffixes so strptime can parse "31st March 2026".
    normalised = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text)

    # 1. Search near explicit deadline labels.
    for m in _DEADLINE_INTRO_RE.finditer(normalised):
        window = m.group(1)
        for pattern, fmt in _DATE_PATTERNS:
            dm = pattern.search(window)
            if dm:
                try:
                    return datetime.strptime(dm.group(0), fmt).date().isoformat()
                except ValueError:
                    continue

    # 2. Fall back to any date preceded by a deadline-ish word in a wider window.
    deadline_window_re = re.compile(
        r"(?:deadline|closing|apply\s+by|apply\s+before|applications?\s+close)"
        r".{0,200}?" + _DATE_PATTERNS[0][0].pattern,
        re.IGNORECASE | re.DOTALL,
    )
    m = deadline_window_re.search(normalised)
    if m:
        for pattern, fmt in _DATE_PATTERNS:
            dm = pattern.search(m.group(0))
            if dm:
                try:
                    return datetime.strptime(dm.group(0), fmt).date().isoformat()
                except ValueError:
                    continue
    return None


def _extract_funding(text: str) -> tuple[str | None, str | None]:
    """Return (funding_status, funding_amount) from free-form text."""
    if _SELF_FUNDED_RE.search(text):
        return "Self-funded", None
    if not _FUNDED_RE.search(text):
        return None, None

    funding_status = "Funded"

    # Try to capture a stipend/funding amount.
    amount: str | None = None
    m = _STIPEND_RE.search(text)
    if m:
        amount = f"£{m.group(1).replace(',', '')}"
    else:
        # Look for raw £ numbers near funding words.
        for m in _FEE_AMOUNT_RE.finditer(text):
            amount = f"£{m.group(1).replace(',', '')}"
            break

    return funding_status, amount


def _extract_supervisor(text: str, tree: HTMLParser) -> tuple[str | None, str | None]:
    """Return (name, email) using label proximity and page-wide titled names/mailtos."""
    name: str | None = None
    emails: list[str] = []

    # Gather titled names near a supervisor label.
    for m in _SUPERVISOR_LABEL_RE.finditer(text):
        window = m.group(1)
        nm = _TITLE_RE.search(window)
        if nm:
            name = nm.group(0).strip()
            # Look for an email in the same window.
            em = _EMAIL_RE.search(window)
            if em and not _is_generic_mailbox(em.group(1)):
                emails.append(em.group(1))
            break

    # If no label match, take the first plausible titled person in the whole text.
    if not name:
        m = _TITLE_RE.search(text)
        if m:
            name = m.group(0).strip()

    # Collect all non-generic emails from the page text.
    if not emails:
        for em in _EMAIL_RE.finditer(text):
            addr = em.group(1)
            if not _is_generic_mailbox(addr):
                emails.append(addr)

    # Also gather mailto: links explicitly.
    for a in tree.css("a[href^='mailto:']"):
        href = a.attributes.get("href", "") or ""
        addr = href[len("mailto:"):].split("?")[0].strip()
        if addr and not _is_generic_mailbox(addr):
            emails.append(addr)

    # Prefer an email whose local part matches the supervisor surname.
    email: str | None = None
    surname = _surname_of(name) if name else None
    if surname and emails:
        for addr in emails:
            if surname.lower() in addr.split("@")[0].lower():
                email = addr
                break
    if not email and emails:
        email = emails[0]

    return name, email


def _extract_apply_url(tree: HTMLParser, base_url: str) -> str | None:
    """Best-effort apply/application URL from the page."""
    best: str | None = None
    for a in tree.css("a"):
        href = (a.attributes.get("href") or "").strip()
        text = (a.text(strip=True) or "").strip().lower()
        if not href:
            continue
        absolute = urljoin(base_url, href)
        if any(hint in text for hint in _APPLY_HINTS):
            # Prefer the most explicit "apply" link over generic links.
            if "form" in text or "online" in text or "now" in text:
                return absolute
            if best is None:
                best = absolute
    return best


def _classify_for_hei(
    text: str, hei: dict, *, prior_fields: list[str] | None = None
) -> list[tuple[str, float]]:
    """Classify text into canonical disciplines; use config priors if available."""
    priors: list[str] = list(prior_fields) if prior_fields else []
    hei_priors = hei.get("discipline_priors")
    if isinstance(hei_priors, list):
        priors = list(dict.fromkeys(priors + [str(p) for p in hei_priors]))
    return classify(text, prior_fields=priors)


def _select_text(tree: HTMLParser, selector: str | None) -> str | None:
    if not selector:
        return None
    node = tree.css_first(selector)
    if node is None:
        return None
    return (node.text(strip=True) or "").strip() or None


def _select_href(tree: HTMLParser, selector: str | None, base_url: str) -> str | None:
    if not selector:
        return None
    node = tree.css_first(selector)
    if node is None:
        return None
    href = (node.attributes.get("href") or "").strip()
    if href:
        return urljoin(base_url, href)
    return None


def _surname_of(name: str | None) -> str | None:
    if not name:
        return None
    parts = name.strip().split()
    titles = {"professor", "prof", "dr", "ms", "mr", "mrs", "miss"}
    while parts and parts[0].lower().rstrip(".") in titles:
        parts = parts[1:]
    if not parts:
        return None
    return parts[-1]


def _is_generic_mailbox(addr: str) -> bool:
    local = addr.split("@", 1)[0].lower()
    tokens = {t for t in local.replace("-", ".").replace("_", ".").split(".") if t}
    for tok in tokens:
        for root in _GENERIC_MAILBOX_ROOTS:
            if root in tok:
                return True
    return False


def _infer_country(text: str, url: str) -> str:
    """Best-effort country inference when config country is missing."""
    low = text.lower()
    for city, country in _CITY_COUNTRY_HINTS.items():
        if city in low:
            return country
    # Domain-level UK detection: anything under .ac.uk is UK, but we cannot tell
    # which country; default to England as the most common case.
    if ".ac.uk" in url.lower():
        return "England"
    return "England"


def _coalesce(llm_value: T | None, fallback: T | None) -> T | None:
    """Prefer LLM value when present and non-empty."""
    if llm_value is None:
        return fallback
    if isinstance(llm_value, str) and not llm_value.strip():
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
    # Reject placeholder/relative fragments that are clearly not URLs.
    if href.startswith("#") or href.lower().startswith(("javascript:", "mailto:", "tel:")):
        return None
    return urljoin(base_url, href)


def _clean_email(value: Any) -> str | None:
    if not value:
        return None
    addr = str(value).strip()
    if not _EMAIL_RE.search(addr):
        return None
    # Extract just the address in case the model added punctuation/spaces.
    addr = _EMAIL_RE.search(addr).group(1)
    if _is_generic_mailbox(addr):
        return None
    return addr
