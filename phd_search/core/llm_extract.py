"""Structured LLM extraction helpers for web-page text.

Each function builds a deterministic prompt + JSON schema, asks the configured LLM to
extract the requested fields, and returns a plain dict. Callers decide whether to use the
result as the primary value or as a fallback signal.
"""
from __future__ import annotations

import json
from typing import Any

from .llm import LLMClient
from .log import log_error


def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    # Try to break at a paragraph boundary.
    cut = text.rfind("\n\n", 0, max_chars)
    if cut < max_chars // 2:
        cut = text.rfind(". ", 0, max_chars)
    if cut < max_chars // 2:
        cut = max_chars
    return text[:cut].strip() + "\n\n[content truncated]"


def _schema_lines(schema: dict[str, Any]) -> str:
    """Human-readable schema description for the prompt."""
    lines = []
    for key, spec in schema.items():
        if isinstance(spec, dict):
            desc = spec.get("description", "")
            type_ = spec.get("type", "any")
            lines.append(f'  "{key}": {type_}  # {desc}')
        else:
            lines.append(f'  "{key}": {spec}')
    return "\n".join(lines)


def _system_prompt(schema: dict[str, Any]) -> str:
    return (
        "You are a precise extraction assistant. Read the provided web-page text and "
        "return a single JSON object matching the schema below. Use null for missing or "
        "uncertain fields. Do not invent values, URLs, emails, or dates that are not in "
        "the text. Do not wrap the JSON in markdown. Return only valid JSON.\n\n"
        f"Schema:\n{_schema_lines(schema)}"
    )


async def _run_extraction(
    client: LLMClient,
    text: str,
    schema: dict[str, Any],
    user_prefix: str,
    max_chars: int,
) -> dict[str, Any]:
    body = _truncate(text, max_chars)
    messages = [
        {"role": "system", "content": _system_prompt(schema)},
        {
            "role": "user",
            "content": f"{user_prefix}\n\n---PAGE TEXT---\n{body}\n\n---END PAGE TEXT---\n\nReturn JSON:",
        },
    ]
    try:
        raw = await client.complete(messages, json_schema=schema)
        return _parse_json(raw, schema)
    except Exception as e:  # noqa: BLE001
        log_error(
            "LLM extraction request failed",
            context={"user_prefix": user_prefix[:200], "schema_keys": list(schema.keys())},
            exc=e,
        )
        return {"_llm_error": str(e)}


def _parse_json(raw: str, schema: dict[str, Any]) -> dict[str, Any]:
    """Best-effort JSON parse; strip markdown fences, validate top-level keys."""
    text = raw.strip()
    # Strip markdown code fences if present.
    if text.startswith("```"):
        text = text.strip("`").strip()
        if text.lower().startswith("json"):
            text = text[4:].strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # Try to find the first `{` ... `}` block.
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                data = json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                return {"_llm_error": "unparseable JSON response"}
        else:
            return {"_llm_error": "unparseable JSON response"}

    if not isinstance(data, dict):
        log_error(
            "LLM returned non-object JSON",
            context={"raw_type": type(data).__name__, "raw_preview": str(data)[:200]},
        )
        return {"_llm_error": "LLM returned a non-object JSON"}

    # Ensure all expected keys exist, defaulting to None.
    out: dict[str, Any] = {"_llm_error": None}
    for key in schema:
        if key == "_llm_error":
            continue
        out[key] = data.get(key)
    return out


_STUDENTSHIP_SCHEMA: dict[str, Any] = {
    "title": {"type": "string | null", "description": "Project/studentship title."},
    "description": {"type": "string | null", "description": "One-paragraph plain-text summary."},
    "deadline": {"type": "string | null", "description": "Application deadline as YYYY-MM-DD, or raw text like 'Rolling' / 'None specified'."},
    "funding_status": {"type": "string | null", "description": "One of: Funded, Self-funded, Partially funded, or null."},
    "funding_amount": {"type": "string | null", "description": "Stipend/salary amount if given, e.g. '£18000'."},
    "funding_source": {"type": "string | null", "description": "Funding body or scholarship name if mentioned."},
    "supervisor_name": {"type": "string | null", "description": "Lead supervisor full name with title, e.g. 'Dr Anna Smith'."},
    "supervisor_email": {"type": "string | null", "description": "Personal supervisor email only; ignore admissions/enquiries mailboxes."},
    "apply_url": {"type": "string | null", "description": "Application URL that appears literally in the text."},
    "disciplines": {"type": "list[string]", "description": "Up to 3 relevant academic disciplines/fields."},
}


_SUPERVISOR_SCHEMA: dict[str, Any] = {
    "name": {"type": "string | null", "description": "Full name as shown on the page."},
    "email": {"type": "string | null", "description": "Personal email; ignore admissions/enquiries/etc."},
    "expertise": {"type": "string | null", "description": "Research interests/expertise blurb, max 400 words."},
    "profile_confidence": {"type": "string | null", "description": "high/medium/low — does this page actually belong to the expected supervisor?"},
}


_PROJECT_LINK_SCHEMA: dict[str, Any] = {
    "links": {
        "type": "list[object]",
        "description": "PhD/project links found on the listing page.",
    }
}


async def extract_studentship(
    client: LLMClient,
    text: str,
    url: str,
    hei_name: str,
    country: str | None = None,
    *,
    max_chars: int = 12000,
) -> dict[str, Any]:
    """Extract studentship fields from cleaned page text.

    Returns a dict with the schema keys, plus ``_llm_error`` on failure.
    """
    ctx = f"Source: {hei_name}"
    if country:
        ctx += f", {country}"
    ctx += f"\nURL: {url}"
    return await _run_extraction(
        client,
        text,
        _STUDENTSHIP_SCHEMA,
        f"Extract the PhD studentship/project details from this web page.\n{ctx}",
        max_chars,
    )


async def extract_grouped_section(
    client: LLMClient,
    section_text: str,
    section_title: str,
    url: str,
    hei_name: str,
    country: str | None = None,
    *,
    max_chars: int = 4000,
) -> dict[str, Any]:
    """Extract one studentship from a section of a grouped/accordion page.

    The section may be an individual project advert embedded in a larger page.
    Returns a dict with the standard studentship schema keys plus a ``skip``
    boolean. ``skip`` is true when the section is not an advert (e.g. a theme
    heading or generic blurb).
    """
    schema: dict[str, Any] = {
        **_STUDENTSHIP_SCHEMA,
        "skip": {
            "type": "boolean | null",
            "description": "Set to true if this section is not an individual project/studentship advert.",
        },
    }
    ctx = f"Source: {hei_name}"
    if country:
        ctx += f", {country}"
    ctx += f"\nPage URL: {url}\nSection heading: {section_title}"
    prefix = (
        "Extract the PhD studentship/project details from this single section of a "
        "larger grouped page. The section heading is shown above. "
        "If the section is only a theme/subject heading or generic blurb with no "
        "specific project, set 'skip' to true and return null for other fields. "
        "Do not invent values, URLs, emails, or dates that are not in the text.\n"
        f"{ctx}"
    )
    return await _run_extraction(client, section_text, schema, prefix, max_chars)


async def extract_supervisor_profile(
    client: LLMClient,
    text: str,
    url: str,
    expected_name: str,
    *,
    max_chars: int = 8000,
) -> dict[str, Any]:
    """Extract supervisor email + expertise from a staff profile page.

    Also returns a confidence score so callers can reject mis-identified profile URLs.
    """
    prefix = (
        f"Extract supervisor details from this staff profile page.\n"
        f"Expected supervisor: {expected_name}\n"
        f"URL: {url}\n"
        "Only return an email if it is a personal supervisor address, not a shared mailbox."
    )
    return await _run_extraction(
        client,
        text,
        _SUPERVISOR_SCHEMA,
        prefix,
        max_chars,
    )


async def extract_project_links(
    client: LLMClient,
    text: str,
    listing_url: str,
    *,
    max_chars: int = 10000,
) -> list[dict[str, str]]:
    """Ask the LLM to pick PhD/project links from a listing page.

    Returns a list of ``{"title": ..., "url": ...}`` records. URLs should be absolute
    or relative; the caller resolves them.
    """
    schema: dict[str, Any] = {
        "links": {
            "type": "list[object]",
            "description": "PhD/project opportunity links on the page.",
        }
    }
    # Inner schema is described in the prompt only; the model is asked to return objects.
    prefix = (
        "Extract PhD / doctoral / studentship / research-project links from this listing page.\n"
        f"Listing URL: {listing_url}\n"
        "Return a JSON object with a 'links' array. Each item must have 'title' and 'url'. "
        "Only include links that point to individual project/opportunity pages, not navigation. "
        "Prefer absolute URLs; if only relative URLs are present, keep them relative."
    )
    result = await _run_extraction(
        client,
        text,
        schema,
        prefix,
        max_chars,
    )
    links = result.get("links") or []
    if not isinstance(links, list):
        return []
    out = []
    for item in links:
        if isinstance(item, dict) and item.get("url"):
            out.append({"title": str(item.get("title", "")), "url": str(item["url"])})
    return out


_PAGE_LINK_CLASSIFICATION_SCHEMA: dict[str, Any] = {
    "page_type": {
        "type": "string",
        "description": (
            "One of: opportunity, funding_info, listing, irrelevant. "
            "'opportunity' = an individual PhD/doctoral research advert. "
            "'funding_info' = a funding body, scholarship, or eligibility page for PhD/doctoral research. "
            "'listing' = an index/list page pointing to opportunities, funding pages, or more listings. "
            "'irrelevant' = navigation, news, about, taught-course, or other non-relevant page."
        ),
    },
    "reason": {
        "type": "string | null",
        "description": "Brief explanation of the classification decision.",
    },
    "links": {
        "type": "list[object]",
        "description": (
            "For the most promising internal links on the page, classify each as "
            "opportunity, funding_info, listing, or ignore. Each item must have 'url' and 'type'. "
            "Only include links that appear to lead to relevant HEI pages; skip navigation/menus."
        ),
    },
}


async def classify_page_and_links(
    client: LLMClient,
    text: str,
    page_url: str,
    candidate_links: list[dict[str, str]],
    *,
    max_chars: int = 10000,
    max_links: int = 60,
) -> dict[str, Any]:
    """Ask the LLM to classify a crawled page and its internal links.

    Returns a dict with keys: page_type, reason, links.
    page_type is one of "opportunity", "funding_info", "listing", "irrelevant".
    links is a list of {"url": str, "type": str}.
    """
    # Truncate candidate links so the prompt stays compact.
    trimmed_links = candidate_links[:max_links]
    links_block = "\n".join(
        f"- url: {item.get('url', '')}\n  text: {item.get('title', '')}"
        for item in trimmed_links
    )
    prefix = (
        "Classify this web page and its internal links. Read the page text semantically; "
        "do not rely on exact keyword matches. Recognise PhD/doctoral research adverts, "
        "funding/scholarship pages, listing/index pages, and irrelevant navigation.\n\n"
        f"Page URL: {page_url}\n\n"
        "Candidate links (url + visible text):\n"
        f"{links_block}\n\n"
        "Rules:\n"
        "- 'opportunity': page describes one specific PhD/doctoral research project or studentship.\n"
        "- 'funding_info': page describes a scholarship, funding body, or eligibility for PhD/doctoral research degrees.\n"
        "  It is NOT for taught masters, undergrad, or generic university funding unless it clearly covers doctoral research.\n"
        "- 'listing': page is an index of opportunities, funding pages, or subject areas.\n"
        "- 'irrelevant': navigation, news, about, staff, taught courses, etc.\n"
        "For each link, choose the most specific type it leads to."
    )
    return await _run_extraction(
        client,
        text,
        _PAGE_LINK_CLASSIFICATION_SCHEMA,
        prefix,
        max_chars,
    )


_FUNDING_INFO_SCHEMA: dict[str, Any] = {
    "title": {"type": "string | null", "description": "Funding body or scholarship name."},
    "funding_body": {"type": "string | null", "description": "University, school, DTP, CDT, council, trust, etc. that provides the funding."},
    "description": {"type": "string | null", "description": "One-paragraph plain-text summary of what the funding covers."},
    "is_phd_relevant": {"type": "boolean | null", "description": "True only if the funding is clearly for PhD/doctoral/postgraduate research degrees. False/null otherwise."},
    "eligible_countries": {"type": "list[string]", "description": "Fee-status categories eligible, e.g. Home, Overseas, International, EU, UK."},
    "eligible_disciplines": {"type": "list[string]", "description": "Subject streams or disciplines the funding is available for."},
    "eligibility_conditions": {"type": "list[string]", "description": "Conditions such as residency, degree class, equality criteria."},
    "application_deadline": {"type": "string | null", "description": "Deadline as YYYY-MM-DD or raw text."},
    "application_url": {"type": "string | null", "description": "Application or more-info URL literally in the text."},
    "funding_amount": {"type": "string | null", "description": "Stipend, fees, or total value text."},
    "duration": {"type": "string | null", "description": "Studentship length, e.g. '3 years'."},
}


async def extract_funding_info(
    client: LLMClient,
    text: str,
    page_url: str,
    hei_name: str,
    country: str | None = None,
    *,
    max_chars: int = 12000,
) -> dict[str, Any]:
    """Extract PhD/doctoral funding/scholarship fields from cleaned page text.

    Returns a dict with the schema keys, plus ``_llm_error`` on failure.
    """
    ctx = f"Source: {hei_name}"
    if country:
        ctx += f", {country}"
    ctx += f"\nURL: {page_url}"
    prefix = (
        "Extract the PhD/doctoral funding or scholarship details from this web page.\n"
        "Read semantically: recognise funding for doctoral research even if the literal word 'PhD' is absent. "
        "If the page is clearly about taught masters, undergraduate, or generic university funding with no doctoral research link, "
        "set is_phd_relevant to false and return null for other fields.\n"
        f"{ctx}"
    )
    return await _run_extraction(
        client,
        text,
        _FUNDING_INFO_SCHEMA,
        prefix,
        max_chars,
    )
