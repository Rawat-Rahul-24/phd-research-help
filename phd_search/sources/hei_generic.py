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
from ..core.classifier import classify, unknown_field_label
from ..core.http_client import HttpClient
from ..core.llm import llm_client
from ..core.llm_extract import (
    classify_page_and_links,
    extract_funding_info,
    extract_grouped_section,
    extract_studentship,
)
from ..core.log import log_error, log_warning
from ..core.models import FundingInfo, Studentship
from ..core.robots import can_fetch
from .base import Source

T = TypeVar("T")

# Anchor text / href tokens that suggest a link points to a PhD/project/funding page.
_PHD_TOKENS = {
    "phd", "ph.d", "doctoral", "doctorate", "studentship", "studentships",
    "research project", "research opportunity", "funded project", "graduate project",
    "postgraduate research", "pg research", "mphil", "mres", "phd project",
    "funding", "scholarship", "scholarships", "fees", "eligibility", "studentship funding",
}

# Href path fragments that often indicate a project detail page.
_PROJECT_PATH_HINTS = {
    "/phd", "phd", "project", "studentship", "doctoral", "opportunity",
    "research-project", "researchproject", "postgraduate-research",
    "pgr", "graduate-school", "findaphd", "find-a-phd",
    "funding", "scholarship", "scholarships", "fees", "eligibility",
}

# Title/h1 fragments that indicate an intermediate listing page, not a project advert.
_GENERIC_TITLE_FRAGMENTS = {
    "postgraduate research opportunities",
    "phd opportunities",
    "phd studentships",
    "research degrees",
    "research programmes",
    "doctoral training",
    "centres for doctoral training",
    "cdt",
    "dtp",
    "graduate school",
    "postgraduate study",
    "study options",
    "research areas",
    "research themes",
    "research groups",
    "school of ",
    "college of ",
}

# Title/h1 fragments that indicate a policy, handbook, or generic info hub page
# that should never be treated as a studentship opportunity.
_IRRELEVANT_TITLE_FRAGMENTS = {
    "pgr policy",
    "pgr strategy",
    "pgr support",
    "pgr handbook",
    "postgraduate researcher handbook",
    "researcher development",
    "code of practice",
    "glossary of terms",
    "our research environment",
    "research environment",
    "student wellbeing",
    "absence policy",
    "student mobility",
    "research progress",
    "submission and final examination",
    "intellectual property",
    "research data management",
    "research integrity",
    "roles and responsibilities",
    "training and development",
    "search for opportunities",
    "partners and collaborations",
    "supervisors and projects",
    "how to apply",
    "eligibility:",
    "assessment:",
    "funding opportunities",
    "scholarships & funding",
    "scholarships and funding",
    "fees and funding",
    "fees & funding",
    "fees policies",
    "fees",
    "paying your fees",
    "we use cookies",
    "number of scholarships",
    "part-time students",
    "part time students",
    "payment methods",
    "self-funded payment methods",
    "payment methods for self-funded students",
    "student debt policy",
    "policies",
    "policy",
    "myglasgow",
    "myglasgow students",
    "file not found",
    "not found",
    "excellence bursaries",
    "minerva scholarships",
    "college scholarships",
    "excellence award",
    "african excellence",
    "caribbean excellence",
    "india excellence",
    "commonwealth scholarship",
    "carnegie masters",
    "rotation projects",
    "growing your career",
}

# Section-title fragments that indicate a generic info block, not an individual
# project/studentship advert, even when the page uses accordion markup.
_GENERIC_SECTION_TITLE_FRAGMENTS = {
    "clarity",
    "application procedure",
    "scholarship information",
    "currently available",
    "currently available phd projects",
    "how to apply",
    "apply now",
    "contact us",
    "entry requirements",
    "fees and funding",
    "fees & funding",
    "support",
    "resources",
    "graduate school",
    "staff research interests",
    "use cookies",
    "study options",
    "overview",
    "useful links",
    "events",
    "eu students",
    "phd, mres, md",
    "mres, md, engd",
    "funding opportunities by region",
    "phd research opportunities",
    "student funding opportunities",
    "scholarships and funding",
    "scholarships & funding",
    "named contact",
    "related programmes",
    "make an enquiry",
    "academic application",
    "scholarship application",
    "postgraduate research opportunities a-z",
    "identify potential supervisors",
    "gather your documents",
    "doctoral training awards",
    "dtas",
    "csc scholarship",
    "china scholarship council",
    "uk/eu",
    "north america",
    "commonwealth/worldwide",
    "funding opportunities by name",
    "view funding opportunities",
    "school and epsrc funded scholarships",
    "mary gibb dunlop",
    "economicsphd",
    "accounting & financephd",
    "pre-sessional courses",
    "fees",
    "contact",
    "eligibility:",
    "assessment:",
    "timeline:",
    "how do i apply",
    "is a distance",
    "are there penalties",
    "will i be allowed",
    "phd scholarships",
    "find out more",
    # PGR handbook / policy / FAQ headings.
    "glossary",
    "introduction",
    "admissions",
    "training and development",
    "student wellbeing",
    "absence policy",
    "student mobility",
    "distance learning",
    "research progress",
    "submission and final examination",
    "intellectual property",
    "research data management",
    "publications arising from research",
    "research integrity",
    "roles and responsibilities",
    "code of practice",
    "pgr policy",
    "pgr strategy",
    "pgr support",
    "our research environment",
    "search for opportunities",
    "partners and collaborations",
    "supervisors and projects",
    "funding opportunities",
    "rotation projects",
    "growing your career",
    "excellence award",
    "caribbean excellence",
    "african excellence",
    "india excellence",
    "commonwealth scholarship",
    "carnegie masters",
    "wellcome trust phd programme",
    "fully funded phd",
    "postgraduate research",
}  # noqa: B033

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
        # Budget knobs (new model).
        self.max_pages_per_hei = int(cfg.get("max_pages_per_hei", 100))
        self.max_listing_pages = int(cfg.get("max_listing_pages", 30))
        self.max_opportunity_pages = int(cfg.get("max_opportunity_pages", 50))
        self.max_funding_info_pages = int(cfg.get("max_funding_info_pages", 30))
        # Legacy knobs (kept for backwards compatibility).
        self.max_detail_pages = int(cfg.get("max_detail_pages_per_hei", 50))
        self.listing_depth = int(cfg.get("listing_depth", 1))
        self.listing_fetch_timeout = float(cfg.get("listing_fetch_timeout_seconds", 30))
        self.detail_fetch_timeout = float(cfg.get("detail_fetch_timeout_seconds", 30))
        self.require_discipline_match_default = bool(cfg.get("require_discipline_match", True))
        # Deadline filtering.
        self.skip_past_deadline_default = bool(cfg.get("skip_past_deadline", True))
        self.require_deadline_default = bool(cfg.get("require_deadline", False))
        self.default_deadline_default = cfg.get("default_deadline")
        self._field_keywords: dict[str, list[str]] | None = None
        # Optional LLM extraction.
        self._llm_client = llm_client()
        self._llm_enabled_default = bool(cfg.get("llm_enabled", False))
        self._llm_max_pages = int(cfg.get("llm_max_pages_per_hei", self.max_opportunity_pages))
        self._llm_max_sections_per_page = int(cfg.get("llm_max_sections_per_page", 20))

    async def run(self) -> AsyncIterator[Studentship | FundingInfo]:
        allowed = set(enabled_countries())
        for hei in self.heis:
            if not hei.get("enabled", True):
                continue
            hei_name = hei.get("name", "Unknown HEI")
            country = hei.get("country", "")
            if country not in allowed:
                continue
            try:
                async for item in self._crawl_hei(hei):
                    yield item
            except Exception as e:  # noqa: BLE001
                log_error(
                    "hei-generic HEI crawl aborted",
                    context={"hei": hei_name, "entry_url": hei.get("entry_url") or hei.get("listing_url", "")},
                    exc=e,
                )

    async def _crawl_hei(self, hei: dict) -> AsyncIterator[Studentship | FundingInfo]:
        hei_name = hei.get("name", "Unknown HEI")
        entry_url = hei.get("entry_url") or hei.get("listing_url", "")
        seed_urls = [u for u in hei.get("seed_urls", []) if u]
        if not entry_url:
            if not seed_urls:
                return
            entry_url = seed_urls.pop(0)

        llm_enabled = self._llm_enabled_for(hei)

        # Per-HEI budget overrides (Glasgow needs much larger crawl limits than
        # the conservative global defaults).
        hei_max_pages = int(hei.get("max_pages_per_hei", self.max_pages_per_hei))
        hei_max_listing = int(hei.get("max_listing_pages", self.max_listing_pages))
        hei_max_opp = int(hei.get("max_opportunity_pages", self.max_opportunity_pages))
        hei_max_fund = int(hei.get("max_funding_info_pages", self.max_funding_info_pages))
        hei_depth = int(hei.get("listing_depth", self.listing_depth))

        discovered = await self._discover_pages(
            entry_url,
            hei,
            seed_urls=seed_urls,
            use_llm=llm_enabled,
            max_pages_per_hei=hei_max_pages,
            max_listing_pages=hei_max_listing,
            max_opportunity_pages=hei_max_opp,
            max_funding_info_pages=hei_max_fund,
            listing_depth=hei_depth,
        )
        opportunity_urls = discovered["opportunities"]
        funding_urls = discovered["funding_info"]

        if not opportunity_urls and not funding_urls:
            log_warning(
                "hei-generic: no relevant pages found",
                context={"hei": hei_name, "entry_url": entry_url, "seeds": seed_urls},
            )
            return

        # Process funding URLs before opportunities. Funding pages are typically
        # far fewer than opportunity pages, and their structured extraction
        # (eligibility, amount, disciplines) is critical for the studentship
        # -> funding link step. This guarantees that the LLM budget is spent on
        # funding extraction first when LLM is enabled.
        llm_used = 0
        for url in funding_urls:
            use_llm = llm_enabled and llm_used < self._llm_max_pages
            try:
                f = await self._parse_funding_info_page(url, hei, use_llm=use_llm)
            except Exception as e:  # noqa: BLE001
                log_error(
                    "hei-generic: skip funding-info page",
                    context={"hei": hei_name, "url": url, "use_llm": use_llm},
                    exc=e,
                )
                continue
            if use_llm:
                llm_used += 1
            if f is not None:
                yield f

        for url in opportunity_urls:
            use_llm = llm_enabled and llm_used < self._llm_max_pages
            try:
                parsed = await self._parse_detail_page(url, hei, use_llm=use_llm)
            except Exception as e:  # noqa: BLE001
                log_error(
                    "hei-generic: skip detail page",
                    context={"hei": hei_name, "url": url, "use_llm": use_llm},
                    exc=e,
                )
                continue
            if use_llm:
                llm_used += 1
            if parsed is None:
                continue
            if isinstance(parsed, list):
                for s in parsed:
                    yield s
            else:
                yield parsed

    async def _discover_pages(
        self,
        entry_url: str,
        hei: dict,
        *,
        seed_urls: list[str] | None = None,
        use_llm: bool,
        max_pages_per_hei: int | None = None,
        max_listing_pages: int | None = None,
        max_opportunity_pages: int | None = None,
        max_funding_info_pages: int | None = None,
        listing_depth: int | None = None,
    ) -> dict[str, list[str]]:
        """Return lists of opportunity and funding-info URLs discovered from the entry point.

        ``seed_urls`` are additional starting pages queued at depth 0, useful when a single
        entry point does not reach all college/school opportunity hubs.

        Uses an LLM to classify pages and links when enabled; otherwise falls back to the
        existing heuristic listing-page detector.

        Budget knobs can be passed explicitly; otherwise they fall back to the source-level
        defaults.  Per-HEI config overrides should be resolved by the caller (see
        ``_crawl_hei``) so that individual universities can raise their crawl limits.
        """
        max_pages = max_pages_per_hei if max_pages_per_hei is not None else self.max_pages_per_hei
        max_listing = max_listing_pages if max_listing_pages is not None else self.max_listing_pages
        max_opp = max_opportunity_pages if max_opportunity_pages is not None else self.max_opportunity_pages
        max_fund = max_funding_info_pages if max_funding_info_pages is not None else self.max_funding_info_pages
        max_depth = listing_depth if listing_depth is not None else self.listing_depth

        base_domain = urlparse(entry_url).netloc
        seen: set[str] = {entry_url}
        listing_queue: list[tuple[str, int]] = [(entry_url, 0)]
        for seed in seed_urls or []:
            if seed not in seen:
                seen.add(seed)
                listing_queue.append((seed, 0))
        listing_fetched = 0
        pages_fetched = 0
        opportunity_urls: list[str] = []
        funding_urls: list[str] = []

        while listing_queue and pages_fetched < max_pages:
            listing_url, current_depth = listing_queue.pop(0)
            listing_html = await self._fetch_html(listing_url)
            if not listing_html:
                continue
            pages_fetched += 1
            listing_fetched += 1
            if listing_fetched > max_listing:
                break

            tree = HTMLParser(listing_html)
            body_text = _extract_clean_text(tree)
            candidate_links = self._extract_candidate_links(tree, listing_url, hei)

            # Heuristic link/page classification is kept even when LLM extraction
            # is enabled. Experience with the Glasgow site showed that the LLM
            # classifier misses deeper scholarship/project pages that the heuristic
            # BFS successfully reaches (e.g., /scholarships/stfc/). The LLM is used
            # for richer field extraction once a page is discovered.
            classification = self._heuristic_classify_page(
                tree, body_text, listing_url, candidate_links, hei
            )

            # Safety net: grouped/accordion pages are single URLs that contain
            # many distinct project sections; treat them as an opportunity page.
            if classification.get("page_type") != "opportunity" and _page_is_grouped_opportunities(
                tree, body_text, listing_url, hei
            ):
                classification = {
                    "page_type": "opportunity",
                    "reason": "grouped opportunity page",
                    "links": [],
                }

            page_type = classification.get("page_type", "irrelevant")
            if page_type == "opportunity" and len(opportunity_urls) < max_opp:
                opportunity_urls.append(listing_url)
            elif page_type == "funding_info" and len(funding_urls) < max_fund:
                funding_urls.append(listing_url)
            elif page_type == "listing":
                for link in classification.get("links", []):
                    link_type = link.get("type", "ignore")
                    link_url = link.get("url", "")
                    if not link_url or link_url in seen:
                        continue
                    # Validate link is within the HEI domain.
                    absolute = urljoin(listing_url, link_url)
                    parsed = urlparse(absolute)
                    if parsed.netloc != base_domain:
                        if not parsed.netloc.endswith(base_domain.replace("www.", "")) and not base_domain.endswith(parsed.netloc.replace("www.", "")):
                            continue
                    seen.add(absolute)

                    # Heuristic mode is lossy: validate non-listing classifications by fetching
                    # the target page. If it is actually a listing, follow it instead.
                    # Funding links are sticky: a scholarship/funding page should not be
                    # reclassified as an individual opportunity just because it contains
                    # deadline/funding signals.
                    validated_type = link_type
                    if not use_llm and link_type in {"opportunity", "funding_info"}:
                        if pages_fetched < max_pages:
                            target_html = await self._fetch_html(absolute)
                            if target_html:
                                pages_fetched += 1
                                target_tree = HTMLParser(target_html)
                                target_text = _extract_clean_text(target_tree)
                                if _page_is_grouped_opportunities(
                                    target_tree, target_text, absolute, hei
                                ):
                                    # Grouped/accordion pages are single URLs that contain
                                    # many distinct project sections.
                                    validated_type = "opportunity"
                                elif _page_looks_like_listing(target_tree, target_text, absolute, hei):
                                    validated_type = "listing"
                                elif link_type == "opportunity":
                                    target_classification = self._heuristic_classify_page(
                                        target_tree, target_text, absolute,
                                        self._extract_candidate_links(target_tree, absolute, hei), hei
                                    )
                                    target_type = target_classification.get("page_type", link_type)
                                    if target_type in {"listing", "opportunity", "funding_info"}:
                                        validated_type = target_type
                                elif link_type == "funding_info":
                                    # Do not treat generic scholarships/fees hubs as PhD
                                    # funding sources; only keep pages that explicitly discuss
                                    # PhD/doctoral/studentship support.
                                    target_title = _extract_title(target_tree, site_name=hei.get("name")) or ""
                                    if not _funding_page_looks_phd_relevant(target_text, target_title):
                                        validated_type = "ignore"
                                    elif _page_looks_like_funding_listing(
                                        target_tree, absolute, hei
                                    ):
                                        validated_type = "listing"
                                # If fetch fails, keep the original classification.

                    if validated_type == "listing" and current_depth < max_depth:
                        listing_queue.append((absolute, current_depth + 1))
                        continue

                    if validated_type == "opportunity":
                        if len(opportunity_urls) < max_opp:
                            opportunity_urls.append(absolute)
                    elif validated_type == "funding_info":
                        if len(funding_urls) < max_fund:
                            funding_urls.append(absolute)

        return {"opportunities": opportunity_urls, "funding_info": funding_urls}

    def _extract_candidate_links(
        self, tree: HTMLParser, base_url: str, hei: dict
    ) -> list[dict[str, str]]:
        """Return internal links that pass the conservative pre-filter."""
        base_domain = urlparse(base_url).netloc
        href_hints = [h.lower() for h in hei.get("href_hints", [])]
        out: list[dict[str, str]] = []
        seen: set[str] = set()
        for a in tree.css("a"):
            href = (a.attributes.get("href") or "").strip()
            text = (a.text(strip=True) or "").strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            if any(href.lower().endswith(ext) for ext in _SKIP_EXTENSIONS):
                continue
            absolute = urljoin(base_url, href)
            parsed = urlparse(absolute)
            if parsed.netloc != base_domain:
                if not parsed.netloc.endswith(base_domain.replace("www.", "")) and not base_domain.endswith(parsed.netloc.replace("www.", "")):
                    continue
            if not _looks_like_project_link(text, href, href_hints, require_token=False):
                continue
            if absolute in seen:
                continue
            seen.add(absolute)
            out.append({"title": text, "url": absolute})
        return out

    async def _llm_classify_page(
        self, tree: HTMLParser, page_url: str, candidate_links: list[dict[str, str]], hei: dict
    ) -> dict[str, Any]:
        """Classify a page and its candidate links using the LLM."""
        body_text = _extract_clean_text(tree)
        try:
            result = await classify_page_and_links(
                self._llm_client, body_text, page_url, candidate_links
            )
        except Exception as e:  # noqa: BLE001
            log_error(
                "hei-generic: LLM page classification failed",
                context={"hei": hei.get("name"), "url": page_url},
                exc=e,
            )
            return {"page_type": "irrelevant", "reason": "LLM error", "links": []}
        return result

    def _heuristic_classify_page(
        self,
        tree: HTMLParser,
        body_text: str,
        page_url: str,
        candidate_links: list[dict[str, str]],
        hei: dict,
    ) -> dict[str, Any]:
        """Fallback page/link classification when LLM is disabled."""
        h1 = tree.css_first("h1")
        h1_text = (h1.text(strip=True) or "").strip() if h1 else ""
        href_hints = [h.lower() for h in hei.get("href_hints", [])]

        # A page whose URL is clearly a specific funding/scholarship/bursary
        # scheme takes precedence over body-level project signals. Such pages
        # often contain deadline, stipend and eligibility text that would
        # otherwise make them look like individual opportunities, but the URL
        # path shows they are a funding source (e.g., /scholarships/stfc/).
        # Bare hubs such as /scholarships/ or /scholarships/index.html are
        # excluded because they are listings, not funding sources.
        funding_url_markers = {"/scholarships/", "/funding/", "/bursaries/", "/studentship-funding/"}
        url_lower = page_url.lower()
        path = urlparse(page_url).path.lower().rstrip("/")
        is_funding_path = any(marker in url_lower for marker in funding_url_markers)
        # Require a sub-path beyond the collection root (e.g., /scholarships/stfc/).
        bare_ends = {"/scholarships", "/funding", "/bursaries", "/studentship-funding"}
        is_bare_hub = path in bare_ends or path.endswith(("/index.html", "/index.php"))

        # Classify candidate links once; reused below.
        typed_links: list[dict[str, str]] = []
        for link in candidate_links:
            url = link.get("url", "")
            text = link.get("title", "")
            if not url:
                continue
            link_type = _heuristic_classify_link(text, url, href_hints)
            if link_type != "ignore":
                typed_links.append({"title": text, "url": url, "type": link_type})

        if is_funding_path and is_bare_hub:
            return {
                "page_type": "listing",
                "reason": "bare funding/scholarship hub is a listing",
                "links": typed_links,
            }

        if is_funding_path and not is_bare_hub:
            if _funding_page_looks_phd_relevant(body_text, h1_text):
                return {
                    "page_type": "funding_info",
                    "reason": "URL path indicates PhD scholarship/funding page",
                    "links": [],
                }

        # Grouped/accordion pages are single URLs that contain many projects.
        if _page_is_grouped_opportunities(tree, body_text, page_url, hei):
            return {
                "page_type": "opportunity",
                "reason": "grouped opportunity page",
                "links": [],
            }

        # If the page itself looks like an opportunity, consume it directly.
        if h1_text and not _is_generic_title(h1_text) and _page_has_project_signals(body_text):
            return {
                "page_type": "opportunity",
                "reason": "specific h1 with project signals",
                "links": [],
            }

        if h1_text and _is_irrelevant_title(h1_text):
            return {
                "page_type": "irrelevant",
                "reason": "policy/handbook/info-hub h1",
                "links": [],
            }
        if h1_text and _is_generic_title(h1_text):
            return {
                "page_type": "listing",
                "reason": "generic h1 indicates listing",
                "links": typed_links,
            }
        if len(candidate_links) >= 5 and not _page_has_project_signals(body_text):
            return {
                "page_type": "listing",
                "reason": "many links, no project signals",
                "links": typed_links,
            }
        if typed_links:
            return {
                "page_type": "listing",
                "reason": "candidate links suggest listing",
                "links": typed_links,
            }
        return {"page_type": "irrelevant", "reason": "no clear classification", "links": []}

    def _llm_enabled_for(self, hei: dict) -> bool:
        if self._llm_client is None:
            return False
        return bool(hei.get("use_llm", self._llm_enabled_default))

    def _deadline_accepted(
        self, deadline: str | None, hei: dict, *, context: dict | None = None
    ) -> bool:
        """Return True if a studentship's deadline passes configured filters.

        Past deadlines are dropped when ``skip_past_deadline`` is enabled. Rows
        with no deadline are dropped only when ``require_deadline`` is enabled;
        by default missing deadlines are retained so we do not over-filter HEIs
        whose pages do not publish dates.
        """
        from datetime import date

        skip_past = bool(hei.get("skip_past_deadline", self.skip_past_deadline_default))
        require_deadline = bool(hei.get("require_deadline", self.require_deadline_default))

        if deadline is None:
            if require_deadline:
                log_warning(
                    "hei-generic: skipping row with missing deadline",
                    context=context,
                )
                return False
            return True

        if skip_past:
            try:
                deadline_date = date.fromisoformat(deadline)
            except ValueError:
                return True
            if deadline_date < date.today():
                log_warning(
                    "hei-generic: skipping row with past deadline",
                    context={**(context or {}), "deadline": deadline},
                )
                return False
        return True

    def _apply_default_deadline(
        self, deadline: str | None, hei: dict, raw: dict[str, Any]
    ) -> str | None:
        """Return a per-HEI default deadline when no explicit date was found.

        The default is recorded in ``raw["deadline_default"]`` so consumers know
        the date was inferred, not extracted from the advert.
        """
        if deadline:
            return deadline
        default = hei.get("default_deadline", self.default_deadline_default)
        if default:
            raw["deadline_default"] = True
            raw["deadline_source"] = "hei default"
            return str(default)
        return None

    async def _parse_detail_page(
        self, url: str, hei: dict, *, use_llm: bool = False
    ) -> Studentship | list[Studentship] | None:
        hei_name = hei.get("name", "Unknown HEI")
        html = await self._fetch_html(url)
        if not html:
            return None

        tree = HTMLParser(html)
        body_text = _extract_clean_text(tree)

        # Grouped/accordion pages contain many opportunities on one URL.
        if _page_is_grouped_opportunities(tree, body_text, url, hei):
            log_warning(
                "hei-generic: parsing grouped opportunity page",
                context={"hei": hei_name, "url": url},
            )
            return await self._parse_grouped_page(
                url, hei, tree, body_text, use_llm=use_llm
            )

        return await self._parse_single_detail_page(
            url, hei, tree, body_text, use_llm=use_llm
        )

    async def _parse_single_detail_page(
        self,
        url: str,
        hei: dict,
        tree: HTMLParser,
        body_text: str,
        *,
        use_llm: bool = False,
    ) -> Studentship | None:
        hei_name = hei.get("name", "Unknown HEI")
        country = hei.get("country", "")
        title = _extract_title(tree, site_name=hei_name)
        if not title or len(title) < 10:
            # Probably not a project page; skip.
            return None

        # Drop policy/handbook/info-hub pages that were discovered despite
        # navigation filters (e.g. via a direct seed URL).
        if _is_irrelevant_title(title):
            log_warning(
                "hei-generic: skipping irrelevant page treated as detail",
                context={"hei": hei_name, "url": url, "title": title},
            )
            return None

        raw_description = body_text[:4000]

        # Guard against intermediate listing pages masquerading as project pages.
        if _page_looks_like_listing(tree, body_text, url, hei):
            log_warning(
                "hei-generic: skipping listing page treated as detail",
                context={"hei": hei_name, "url": url, "title": title},
            )
            return None

        # Compose a rich text string for classification and heuristics.
        combined = f"{title}\n{body_text}"

        # If config omitted country, try to infer from the page text / city mentions.
        if not country:
            country = _infer_country(combined, url)

        deadline = _extract_deadline(combined)
        funding_status, funding_amount = _extract_funding(combined)
        supervisor_name, supervisor_email = _extract_supervisor(combined, tree)
        apply_url = _extract_apply_url(tree, url)
        disciplines: tuple[str, ...] = _classify_for_hei(title, body_text, hei)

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
                disciplines = _classify_for_hei(title, body_text, hei, prior_fields=llm_disciplines)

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

        # Drop out-of-scope rows when no configured discipline matches.
        require_match = hei.get("require_discipline_match", self.require_discipline_match_default)
        if require_match and not hei.get("keep_unmatched", False):
            unknown = unknown_field_label()
            skip_labels = {unknown, "Social Sciences (generic)"}
            if all(d in skip_labels for d in disciplines):
                log_warning(
                    "hei-generic: skipping out-of-scope page",
                    context={"hei": hei_name, "url": url, "title": title, "disciplines": list(disciplines)},
                )
                return None

        raw = {
            "description": raw_description,
            "entry_url": hei.get("entry_url") or hei.get("listing_url", ""),
            "discovered_keywords": list(disciplines),
            "llm_extracted": bool(llm_result),
        }
        deadline = self._apply_default_deadline(deadline, hei, raw)

        if not self._deadline_accepted(
            deadline,
            hei,
            context={"hei": hei_name, "url": url, "title": title},
        ):
            return None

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
            raw=raw,
        )

    async def _parse_grouped_page(
        self,
        url: str,
        hei: dict,
        tree: HTMLParser,
        body_text: str,
        *,
        use_llm: bool = False,
    ) -> list[Studentship]:
        hei_name = hei.get("name", "Unknown HEI")
        country = hei.get("country", "")
        sections = _extract_grouped_sections(tree, url, hei)
        if not sections:
            return []

        page_apply_url = _extract_apply_url(tree, url)
        max_llm_sections = int(
            hei.get("llm_max_sections_per_page", self._llm_max_sections_per_page)
        )
        llm_sections = 0
        results: list[Studentship] = []

        for idx, section in enumerate(sections):
            section_title = section["title"]
            section_text = section["text"]
            fragment = section["fragment"]
            section_element = section["element"]
            section_url = f"{url}#{fragment}" if fragment else url
            dedupe_hint = fragment or f"section-{idx}"

            # LLM is the preferred extractor for each section.
            llm_result: dict[str, Any] | None = None
            if use_llm and self._llm_client is not None and llm_sections < max_llm_sections:
                try:
                    llm_result = await extract_grouped_section(
                        self._llm_client,
                        section_text,
                        section_title,
                        url,
                        hei_name,
                        country,
                    )
                    llm_sections += 1
                except Exception as e:  # noqa: BLE001
                    log_error(
                        "hei-generic: LLM grouped-section extraction failed",
                        context={"hei": hei_name, "url": url, "section": section_title},
                        exc=e,
                    )
                    llm_result = None

            if llm_result and llm_result.get("skip"):
                continue

            title = _coalesce(_as_str(llm_result.get("title")) if llm_result else None, section_title)
            if not title or len(title) < 10:
                continue

            raw_description = section_text[:4000]
            combined = f"{title}\n{raw_description}"

            if not country:
                country = _infer_country(combined, url)

            # Heuristic extraction as baseline / fallback.
            deadline = _extract_deadline(combined)
            funding_status, funding_amount = _extract_funding(combined)
            supervisor_name, supervisor_email = _extract_supervisor(combined, section_element)
            section_apply = _extract_apply_url_from_node(section_element, url)
            apply_url = _coalesce(section_apply, page_apply_url)
            disciplines: tuple[str, ...] = _classify_for_hei(title, section_text, hei)

            # LLM overrides.
            if llm_result:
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
                    disciplines = _classify_for_hei(
                        title, section_text, hei, prior_fields=llm_disciplines
                    )

            funding_source = hei.get("funding_source")

            # Drop out-of-scope rows per section.
            require_match = hei.get(
                "require_discipline_match", self.require_discipline_match_default
            )
            if require_match and not hei.get("keep_unmatched", False):
                unknown = unknown_field_label()
                skip_labels = {unknown, "Social Sciences (generic)"}
                if all(d in skip_labels for d in disciplines):
                    log_warning(
                        "hei-generic: skipping out-of-scope grouped section",
                        context={
                            "hei": hei_name,
                            "url": section_url,
                            "title": title,
                            "disciplines": list(disciplines),
                        },
                    )
                    continue

            raw = {
                "description": raw_description,
                "entry_url": hei.get("entry_url") or hei.get("listing_url", ""),
                "discovered_keywords": list(disciplines),
                "llm_extracted": bool(llm_result),
                "grouped_page": True,
                "section_title": section_title,
                "section_index": idx,
            }
            deadline = self._apply_default_deadline(deadline, hei, raw)

            if not self._deadline_accepted(
                deadline,
                hei,
                context={"hei": hei_name, "url": section_url, "title": title},
            ):
                continue

            results.append(
                Studentship(
                    title=title.strip(),
                    university_name=hei_name,
                    country=country,
                    project_url=section_url,
                    source=self.name,
                    supervisor_name=supervisor_name,
                    supervisor_email=supervisor_email,
                    apply_url=apply_url,
                    funding_status=funding_status,
                    funding_source=funding_source,
                    funding_amount=funding_amount,
                    deadline=deadline,
                    disciplines=disciplines,
                    dedupe_hint=dedupe_hint,
                    raw=raw,
                )
            )

        return results

    async def _parse_funding_info_page(
        self, url: str, hei: dict, *, use_llm: bool = False
    ) -> FundingInfo | None:
        hei_name = hei.get("name", "Unknown HEI")
        country = hei.get("country", "")
        html = await self._fetch_html(url)
        if not html:
            return None

        tree = HTMLParser(html)
        body_text = _extract_clean_text(tree)

        llm_result: dict[str, Any] | None = None
        if use_llm and self._llm_client is not None:
            try:
                llm_result = await extract_funding_info(
                    self._llm_client, body_text, url, hei_name, country
                )
            except Exception as e:  # noqa: BLE001
                log_error(
                    "hei-generic: LLM funding-info extraction failed",
                    context={"hei": hei_name, "url": url},
                    exc=e,
                )
                llm_result = None

        title = _extract_title(tree, site_name=hei_name)
        if not title:
            return None

        if _is_generic_title(title) or _is_irrelevant_title(title):
            log_warning(
                "hei-generic: funding-info page has generic/irrelevant title; skipping",
                context={"hei": hei_name, "url": url, "title": title},
            )
            return None

        if llm_result and not llm_result.get("_llm_error"):
            # LLM extraction succeeded: use it as the primary source of truth.
            title = _coalesce(_as_str(llm_result.get("title")), title)
            is_phd_relevant = bool(llm_result.get("is_phd_relevant"))
            if not is_phd_relevant:
                log_warning(
                    "hei-generic: funding-info page not PhD-relevant; skipping",
                    context={"hei": hei_name, "url": url, "title": title},
                )
                return None
            return FundingInfo(
                title=title.strip(),
                university_name=hei_name,
                country=country,
                page_url=url,
                source=self.name,
                funding_body=_as_str(llm_result.get("funding_body")),
                description=_as_str(llm_result.get("description")),
                is_phd_relevant=True,
                eligible_countries=tuple(_as_list(llm_result.get("eligible_countries"))),
                eligible_disciplines=tuple(_as_list(llm_result.get("eligible_disciplines"))),
                eligibility_conditions=tuple(_as_list(llm_result.get("eligibility_conditions"))),
                application_deadline=_as_str(llm_result.get("application_deadline")),
                application_url=_resolve_url(url, llm_result.get("application_url")),
                funding_amount=_as_str(llm_result.get("funding_amount")),
                duration=_as_str(llm_result.get("duration")),
                raw={
                    "entry_url": hei.get("entry_url") or hei.get("listing_url", ""),
                    "llm_extracted": True,
                },
            )

        # Heuristic fallback when LLM is unavailable or disabled. This keeps the
        # scraper aligned with the rest of the app (which does not require an LLM)
        # and lets funding pages be linked to the opportunities they support.
        is_phd_relevant = _page_has_project_signals(body_text) or _funding_page_looks_phd_relevant(
            body_text, title
        )
        if not is_phd_relevant:
            log_warning(
                "hei-generic: funding-info page not PhD-relevant; skipping",
                context={"hei": hei_name, "url": url, "title": title},
            )
            return None

        # Classify the funding page text to guess eligible disciplines; an empty
        # list will be treated as a university-wide potential match.
        eligible_disciplines = _classify_for_hei(title, body_text, hei)
        deadline = _extract_deadline(body_text)
        funding_status, funding_amount = _extract_funding(body_text)
        apply_url = _extract_apply_url(tree, url)

        return FundingInfo(
            title=title.strip(),
            university_name=hei_name,
            country=country,
            page_url=url,
            source=self.name,
            funding_body=None,
            description=body_text[:2000].strip(),
            is_phd_relevant=True,
            eligible_countries=(),
            eligible_disciplines=eligible_disciplines,
            eligibility_conditions=(),
            application_deadline=deadline,
            application_url=apply_url,
            funding_amount=funding_amount,
            duration=None,
            raw={
                "entry_url": hei.get("entry_url") or hei.get("listing_url", ""),
                "llm_extracted": False,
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


# File extensions to skip when extracting candidate links.
_SKIP_EXTENSIONS = (
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".jpg", ".jpeg", ".png", ".gif", ".svg", ".mp3", ".mp4",
    ".zip", ".tar", ".gz", ".rar", ".7z",
)


def _looks_like_project_link(text: str, href: str, href_hints: list[str], *, require_token: bool = True) -> bool:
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

    if require_token:
        return text_score or href_score
    return True


def _heuristic_classify_link(text: str, url: str, href_hints: list[str]) -> str:
    """Return a best-guess link type for heuristic crawler navigation.

    Only classifies links that already passed the conservative candidate filter.
    Intermediate listing and funding signals are checked before concrete project
    adverts, because broad landing pages are the most common false-positive
    opportunity links.
    """
    low_text = text.lower()
    low_url = url.lower()

    # Funding-info signals in anchor text or URL. Bare collection hubs such as
    # /scholarships/ or /funding/ are treated as listings, not funding sources;
    # only specific scholarship/funding pages (e.g., /scholarships/stfc/) are
    # classified as funding_info.
    funding_text = {
        "funding", "scholarship", "scholarships", "bursary", "bursaries",
        "studentship funding", "doctoral scholarship", "phd scholarship",
        "phd funding", "how to fund", "funding your studies", "fees",
        "eligibility",
    }
    funding_url_tokens = {"funding", "scholarship", "scholarships", "bursary", "bursaries", "fees", "eligibility"}
    has_funding_url_token = any(t in low_url for t in funding_url_tokens)
    has_funding_text = any(t in low_text for t in funding_text)
    path = urlparse(url).path.lower().rstrip("/")
    bare_hub_endings = {
        "/scholarships", "/funding", "/bursaries", "/studentship-funding",
        "/scholarship", "/bursary", "/studentshipfunding",
    }
    is_bare_hub = path in bare_hub_endings or path.endswith(("/index.html", "/index.php"))
    # A bare scholarship/funding hub (e.g. /scholarships/) is a listing that links
    # to specific funding pages; do not classify it as a funding source even when
    # the anchor text contains funding words.
    if has_funding_url_token or has_funding_text:
        if is_bare_hub:
            return "listing"
        return "funding_info"

    # Intermediate listing / subject area signals. These are checked before project
    # adverts to avoid classifying broad landing pages as opportunities.
    listing_text = {
        "research areas", "research themes", "research groups", "projects",
        "studentships", "phd opportunities", "phd projects", "research programmes",
        "areas", "themes", "groups", "subject areas", "opportunities",
    }
    listing_url = {"areas", "themes", "groups", "programmes", "program", "projects", "opportunities"}
    if any(t in low_text for t in listing_text) or any(t in low_url for t in listing_url):
        return "listing"

    # Concrete project / opportunity signals.
    if _looks_like_project_link(text, url, href_hints, require_token=True):
        return "opportunity"

    return "ignore"


def _is_generic_title(text: str) -> bool:
    """Return True if ``text`` is a known listing-page title fragment."""
    low = text.lower()
    return any(fragment in low for fragment in _GENERIC_TITLE_FRAGMENTS)


def _is_irrelevant_title(text: str) -> bool:
    """Return True if ``text`` is a policy/handbook/info-hub title, not a project."""
    low = text.lower()
    return any(fragment in low for fragment in _IRRELEVANT_TITLE_FRAGMENTS)


def _page_has_project_signals(text: str) -> bool:
    """Return True if the page body contains concrete PhD-project signals.

    A generic email address alone (e.g. pgr-policy@, admissions@) is not enough
    to make a page look like an individual studentship advert; it must also have
    a deadline, funding, or supervisor label.
    """
    if _extract_deadline(text):
        return True
    if _SUPERVISOR_LABEL_RE.search(text):
        return True
    if _SELF_FUNDED_RE.search(text):
        return True

    # The broad funding regex matches words like "scholarship" and "stipend"
    # that appear on generic funding-info pages. Only treat it as a page-level
    # project signal when the text also contains a concrete project indicator.
    funded_match = _FUNDED_RE.search(text)
    if funded_match:
        lower = text.lower()
        if any(
            phrase in lower
            for phrase in (
                "this phd",
                "this project",
                "project details",
                "project description",
                "supervisor:",
                "phd student",
                "studentship available",
                "funded phd",
                "funded studentship",
                "funded project",
                "closing date",
                "apply online",
            )
        ):
            return True
    return False


def _funding_page_looks_phd_relevant(text: str, title: str) -> bool:
    """Return True when a funding/scholarship page is likely PhD-relevant.

    Uses the page title plus body text. Taught-masters, undergraduate, and generic
    bursary pages are rejected by requiring PhD/doctoral/studentship language.
    """
    combined = f"{title}\n{text}".lower()
    phd_signals = {
        "phd", "ph.d", "doctoral", "doctorate", "studentship", "studentships",
        "postgraduate research", "pgr", "dphil", "graduate research",
    }
    if not any(s in combined for s in phd_signals):
        return False
    non_phd = {"undergraduate", "undergrad", "taught masters", "taught msc", "mba", "pgce"}
    if any(re.search(rf"\\b{re.escape(s)}\\b", combined) for s in non_phd):
        return False
    return True


def _page_looks_like_listing(
    tree: HTMLParser, body_text: str, url: str, hei: dict
) -> bool:
    """Heuristically decide whether a fetched page is an intermediate listing page."""
    h1 = tree.css_first("h1")
    if h1 is not None:
        h1_text = (h1.text(strip=True) or "").strip()
        if h1_text and _is_generic_title(h1_text):
            return True
    title_node = tree.css_first("title")
    if title_node is not None:
        title_text = (title_node.text(strip=True) or "").strip()
        if title_text and _is_generic_title(title_text):
            return True

    project_link_count = 0
    base_domain = urlparse(url).netloc
    href_hints = [h.lower() for h in hei.get("href_hints", [])]
    for a in tree.css("a"):
        href = (a.attributes.get("href") or "").strip()
        link_text = (a.text(strip=True) or "").strip()
        if not href:
            continue
        absolute = urljoin(url, href)
        parsed = urlparse(absolute)
        if parsed.netloc != base_domain:
            if not parsed.netloc.endswith(base_domain.replace("www.", "")) and not base_domain.endswith(parsed.netloc.replace("www.", "")):
                continue
        if _looks_like_project_link(link_text, href, href_hints, require_token=True):
            project_link_count += 1

    if project_link_count >= 5 and not _page_has_project_signals(body_text):
        return True
    return False


def _page_looks_like_funding_listing(tree: HTMLParser, url: str, hei: dict) -> bool:
    """Return True when a fetched page is a hub listing other funding sources.

    Specific scholarship pages link to sub-sections such as "How to apply" or
    "FAQs"; those texts are generic section titles and are ignored. A hub such
    as ``/scholarships/`` links down into named detail pages
    (``/scholarships/name/``); those are what we count.
    """
    base_domain = urlparse(url).netloc
    base_path = urlparse(url).path
    base_segments = [s for s in base_path.strip("/").split("/") if s]
    if not base_segments:
        return False

    # A hub URL ends in a collection-ish segment (scholarships, funding, ...);
    # a detail URL ends in a specific item slug. Only hubs have children that
    # are other funding sources.
    collection_markers = {
        "scholarship", "scholarships", "funding", "studentship", "studentships",
        "bursary", "bursaries", "opportunities", "awards", "grants", "fees",
    }
    last_segment = base_segments[-1].lower()
    is_collection = any(marker in last_segment for marker in collection_markers)
    if not is_collection:
        return False

    href_hints = [h.lower() for h in hei.get("href_hints", [])]
    deeper_funding = 0
    seen: set[str] = set()
    for a in tree.css("a"):
        href = (a.attributes.get("href") or "").strip()
        link_text = (a.text(strip=True) or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        absolute = urljoin(url, href)
        parsed = urlparse(absolute)
        if parsed.netloc != base_domain:
            if not parsed.netloc.endswith(base_domain.replace("www.", "")) and not base_domain.endswith(parsed.netloc.replace("www.", "")):
                continue
        if absolute in seen:
            continue
        seen.add(absolute)
        segments = [s for s in parsed.path.strip("/").split("/") if s]
        # Only count links that go deeper into the site structure than the
        # current page; sibling/parent links are navigation, not listings.
        if len(segments) <= len(base_segments):
            continue
        if _is_generic_section_title(link_text):
            continue
        if _heuristic_classify_link(link_text, href, href_hints) == "funding_info":
            deeper_funding += 1
            if deeper_funding >= 3:
                return True
    return False


def _extract_grouped_sections(
    tree: HTMLParser, url: str, hei: dict
) -> list[dict[str, Any]]:
    """Extract candidate project sections from a grouped/accordion page.

    Returns a list of dicts with keys: title, text, fragment, element.
    Only sections whose title is non-generic and whose body has concrete
    project-advert signals are kept, so that info hubs ("How to apply",
    "Scholarship information") are not mistaken for grouped opportunity pages.
    """
    sections: list[dict[str, Any]] = []

    # Fast path: Glasgow-style accordion pairs.
    headings = tree.css("div.heading_opener")
    contents = tree.css("div.content_opener")
    if headings and contents and len(headings) == len(contents):
        for idx, (h_node, c_node) in enumerate(zip(headings, contents, strict=False)):
            title = _extract_section_title(h_node)
            if not title or _is_generic_section_title(title):
                continue
            text = c_node.text(separator="\n", strip=True) or ""
            if not text or len(text) < 80:
                continue
            if not _section_body_has_strong_project_signals(text):
                continue
            fragment = _nearest_fragment(h_node) or f"section-{idx}"
            sections.append(
                {
                    "title": title,
                    "text": text,
                    "fragment": fragment,
                    "element": c_node,
                }
            )
        # If the page uses accordion markup, trust only the accordion pairs.
        # Generic info hubs will yield no real sections here and should not fall
        # back to heading-section scanning (which picks up navigation headings).
        return sections

    # Fallback: heading-section scan.
    body = tree.body
    if body is None:
        return []
    current: dict[str, Any] | None = None
    idx = 0
    for node in body.css("*"):
        if node.tag in ("h1", "h2", "h3"):
            if current and current.get("text"):
                title = current.get("title", "")
                if title and not _is_generic_section_title(title):
                    text = current.get("text", "")
                    if len(text) >= 80 and _section_body_has_strong_project_signals(text):
                        fragment = _nearest_fragment(current.get("element")) or f"section-{idx}"
                        sections.append(
                            {
                                "title": title,
                                "text": text,
                                "fragment": fragment,
                                "element": current.get("element"),
                            }
                        )
                        idx += 1
            title = _extract_section_title(node)
            current = {"title": title, "text": "", "element": node}
        elif current is not None and node.tag in ("p", "div", "ul", "ol", "li", "span", "a", "table", "tbody", "tr", "td"):
            # Skip navigation/footer/boilerplate by class.
            cls = (node.attributes.get("class") or "").lower()
            node_id = (node.attributes.get("id") or "").lower()
            if any(token in cls or token in node_id for token in _BOILERPLATE_CLASSES):
                continue
            txt = node.text(separator=" ", strip=True) or ""
            if txt:
                current["text"] = (current.get("text", "") + "\n" + txt).strip()

    # Flush the last section.
    if current and current.get("text"):
        title = current.get("title", "")
        if title and not _is_generic_section_title(title):
            text = current.get("text", "")
            if len(text) >= 80 and _section_body_has_strong_project_signals(text):
                fragment = _nearest_fragment(current.get("element")) or f"section-{idx}"
                sections.append(
                    {
                        "title": title,
                        "text": text,
                        "fragment": fragment,
                        "element": current.get("element"),
                    }
                )

    return sections


def _page_is_grouped_opportunities(
    tree: HTMLParser, body_text: str, url: str, hei: dict
) -> bool:
    """Return True when the page contains multiple distinct project sections."""
    sections = _extract_grouped_sections(tree, url, hei)
    return len(sections) >= 2


def _extract_section_title(node) -> str | None:
    """Return the first non-empty heading text inside a node."""
    for tag in ("h1", "h2", "h3", "h4"):
        for h in node.css(tag):
            text = (h.text(strip=True) or "").strip()
            if text:
                return text
    # If the node itself is a heading.
    if node.tag in ("h1", "h2", "h3", "h4"):
        return (node.text(strip=True) or "").strip() or None
    return None


def _section_body_has_strong_project_signals(text: str) -> bool:
    """Return True if a grouped section body is a concrete PhD project advert.

    Deliberately strict. Generic scholarship/how-to-apply/FAQ blocks often
    contain funding words, a named contact, or even a supervisor name, but
    they lack concrete project-advert language. We only treat
    deadline/funding/supervisor/email as a signal when it appears alongside
    explicit project context ("this PhD", "project details/description", etc.)
    or a project-noun phrase.
    """
    if not text:
        return False
    lower = text.lower()

    # Explicit project-advert phrases are the strongest signal.
    if any(phrase in lower for phrase in _PROJECT_ADVERT_PHRASES):
        return True

    # Explicit project context — "this PhD", "the project", "project details",
    # etc. Single-word "project" is too loose (generic pages talk about "research
    # projects" as a category).
    project_context = any(
        phrase in lower
        for phrase in (
            "this phd",
            "the phd",
            "this project",
            "the project",
            "project details",
            "project description",
            "project summary",
            "research topic",
            "this research",
            "phd will",
            "phd aims",
            "phd project",
            "studentship will",
            "studentship aims",
            "doctoral project",
            "phd student",
        )
    )

    # A supervisor label is a strong signal, but only when accompanied by project
    # context. Generic handbook/research-group pages often list a named contact.
    if _SUPERVISOR_LABEL_RE.search(text) and project_context:
        return True

    # Past-only deadlines should not make a generic block look like a live advert.
    deadline = _extract_deadline(text)
    if deadline:
        from datetime import date
        try:
            if date.fromisoformat(deadline) >= date.today():
                return True
        except ValueError:
            return True

    # Funding/self-funded/supervisor/email signals are common on generic
    # scholarship/how-to-apply/FAQ pages, so they only count when accompanied by
    # explicit project context.
    if project_context:
        if _FUNDED_RE.search(text):
            return True
        if _SELF_FUNDED_RE.search(text):
            return True
        if _SUPERVISOR_NAME_RE.search(text):
            return True
        if _EMAIL_RE.search(text):
            return True

    return False


# Supervisor name pattern used as a project-signal proxy in grouped sections.
# Bound the match to 1-3 name tokens so it does not swallow the following sentence.
# A title followed by a comma or dash is required, and names are capped at
# (title + 3 surname tokens) with a strict word-boundary at the end.
_SUPERVISOR_NAME_RE = re.compile(
    r"\b(?:Dr|Prof|Professor)\.?\s+[A-Z][a-zA-Z\-'\.]+(?:\s+(?:and|&)\s+(?:Dr|Prof|Professor)\.?\s+[A-Z][a-zA-Z\-'\.]+)?(?:\s+[A-Z][a-zA-Z\-'\.]+)?\b",
    re.IGNORECASE,
)


# Explicit project-advert phrases that distinguish real sections from generic
# scholarship/how-to-apply blocks.
_PROJECT_ADVERT_PHRASES = (
    "phd studentship",
    "funded phd",
    "doctoral position",
    "fully funded",
    "studentship available",
    "funded opportunity",
    "project details",
    "project description",
    "project summary",
    "supervisor:",
    "principal investigator",
)


# Section-title patterns that indicate a generic info/FAQ block, not an
# individual project advert. These are matched case-insensitively.
_GENERIC_SECTION_TITLE_PATTERNS = {
    r"^is a .* right for me\??$",
    r"^what .* will i (be able to access|need)\??$",
    r"^how (often|do i|can i|to|will).*$",
    r"^will i be allowed.*$",
    r"^are there .*\??$",
    r"^.*\b(fees|funding|scholarships?)\b.*\b(information|opportunities)\b.*$",
    r"^college scholarships\b",
    r"^commonwealth scholarship",
    r"^carnegie masters",
    r"^.* excellence award\b",
    r"^university of .* (caribbean|african|india) excellence",
    r"^staff research interests\b",
    r"^find out more\b",
    r"^find a scholarship\b",
    r"^alumni discount\b",
    r"^university of sanctuary\b",
    r"^james mccune smith\b",
    r"^.*\bphd scholarships\b.*$",
    r"^(information for|scottish students|english, welsh and northern irish students)\b",
    r"^(description|value|eligibility|assessment|timeline):?\b",
    r"^supervision\b",
    r"^pgr\b",
    r"^pgr (policy|strategy|support)",
    # Numbered handbook/policy sections (e.g. "1. Introduction", "10. Research Progress").
    r"^\d+\.?\s+\w",
    r"^summary of .* changes\b",
    r"^wellcome trust phd programme\b",
    r"^mvls/epsrc fully funded phd\b",
}


def _is_generic_section_title(text: str | None) -> bool:
    """Return True if a section title is a generic info label, not a project title."""
    if not text:
        return True
    low = text.lower()
    if _is_generic_title(text):
        return True
    if _is_irrelevant_title(text):
        return True
    if any(fragment in low for fragment in _GENERIC_SECTION_TITLE_FRAGMENTS):
        return True
    if any(re.search(pat, low) for pat in _GENERIC_SECTION_TITLE_PATTERNS):
        return True
    # Cookie/Clarity banner headings are short and often all-caps.
    if low in {"clarity", "study", "research"}:
        return True
    return False


def _nearest_fragment(node) -> str | None:
    """Find the closest preceding or self anchor id for a node."""
    if node is None:
        return None
    # Check the node's own id or a child anchor.
    node_id = (node.attributes.get("id") or "").strip()
    if node_id:
        return node_id
    for a in node.css("a[id]"):
        aid = (a.attributes.get("id") or "").strip()
        if aid:
            return aid
    # Walk backwards through previous siblings.
    prev = node.prev
    seen = 0
    while prev and seen < 10:
        seen += 1
        prev_id = (prev.attributes.get("id") or "").strip()
        if prev_id:
            return prev_id
        for a in prev.css("a[id]"):
            aid = (a.attributes.get("id") or "").strip()
            if aid:
                return aid
        prev = prev.prev
    return None


def _extract_title(tree: HTMLParser, site_name: str | None = None) -> str | None:
    """Return the most specific non-generic, non-irrelevant page title.

    Tries the h1 first, then the browser <title> tag (split by common
    separators, right-to-left for specificity), then h2/h3. Generic
    listing-page titles and policy/handbook/hub titles are rejected so that,
    for example, Glasgow's generic h1 "Scholarships & funding" does not mask
    the specific browser title part "James McCune Smith PhD Scholarships".

    If ``site_name`` is provided, title-tag parts that are the site name (or
    contain it) are skipped.
    """
    site_name_norm = (site_name or "").strip().lower()

    def _title_acceptable(text: str) -> bool:
        if not text or len(text) < 2:
            return False
        low = text.lower()
        if site_name_norm and (low == site_name_norm or site_name_norm in low):
            return False
        return not _is_generic_title(text) and not _is_irrelevant_title(text)

    h1 = tree.css_first("h1")
    if h1 is not None:
        text = (h1.text(strip=True) or "").strip()
        if _title_acceptable(text):
            return text

    title = tree.css_first("title")
    if title is not None:
        text = (title.text(strip=True) or "").strip()
        for separator in (" - ", " | ", " – ", ": ", "—"):
            if separator in text:
                parts = [p.strip() for p in text.split(separator)]
                # Prefer the right-most (most specific) acceptable part.
                for part in reversed(parts):
                    if _title_acceptable(part):
                        return part
                break
        if _title_acceptable(text):
            return text

    # If the title tag yielded nothing acceptable, h2/h3 are usually section
    # headings. Only trust them when they contain a strong project/funding
    # signal, which catches specific titles such as
    # "Climate economics PhD studentship" while rejecting marketing taglines.
    _TITLE_SIGNALS = {
        "phd", "ph.d", "doctoral", "doctorate", "studentship", "studentships",
        "scholarship", "scholarships", "funding", "bursary", "bursaries",
        "postgraduate research", "pgr", "dphil", "graduate research",
        "research project", "research studentship", "funded project",
    }
    for tag in ("h2", "h3"):
        for node in tree.css(tag):
            text = (node.text(strip=True) or "").strip()
            if _title_acceptable(text) and any(s in text.lower() for s in _TITLE_SIGNALS):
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


def _extract_apply_url_from_node(node, base_url: str) -> str | None:
    """Best-effort apply/application URL within a grouped section node."""
    if node is None:
        return None
    best: str | None = None
    for a in node.css("a"):
        href = (a.attributes.get("href") or "").strip()
        text = (a.text(strip=True) or "").strip().lower()
        if not href:
            continue
        absolute = urljoin(base_url, href)
        if any(hint in text for hint in _APPLY_HINTS):
            if "form" in text or "online" in text or "now" in text:
                return absolute
            if best is None:
                best = absolute
    return best


def _classify_for_hei(
    title: str,
    body_text: str,
    hei: dict,
    *,
    prior_fields: list[str] | None = None,
) -> tuple[str, ...]:
    """Classify a studentship, preferring the title and falling back to title+body.

    The title is the strongest discipline signal. If it yields only generic/unknown
    labels, fall back to the title plus a short body snippet so that descriptive
    body text can still tag the row.
    """
    priors: list[str] = list(prior_fields) if prior_fields else []
    hei_priors = hei.get("discipline_priors")
    if isinstance(hei_priors, list):
        priors = list(dict.fromkeys(priors + [str(p) for p in hei_priors]))

    unknown = unknown_field_label()
    generic_or_unknown = {unknown, "Social Sciences (generic)"}

    title_disciplines = tuple(
        n for n, _ in classify(title, prior_fields=priors)
        if n not in generic_or_unknown
    )
    if title_disciplines:
        return title_disciplines

    snippet = f"{title}\n{body_text[:400]}".strip()
    return tuple(
        n for n, _ in classify(snippet, prior_fields=priors)
        if n not in generic_or_unknown
    )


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
