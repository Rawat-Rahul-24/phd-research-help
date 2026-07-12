"""Two-hop supervisor enrichment.

For every supervisor row that has a `profile_url` but no email/expertise (or all of
them under `--refresh`), fetch the institutional profile page and extract an email and
a research-interest blurb.

Per-university CSS selectors live in `config/universities_seed.yaml` (`profile_selectors`).
When a university has no entry there, or its selectors miss, we fall back to generic
heuristics that work across most UK HEI staff pages:

  * email  — any `<a href="mailto:...">`, skipping obvious generic addresses
             (admissions / enquiries / office / postgraduate-research @ ...).
  * expertise — elements whose class/id contains "research-interest(s)", "research-area",
             or "expertise"; else a heading ("Research interests", "Research areas",
             "Expertise", ...) followed by its sibling text.

This never fails the run: a 404, a robots disallow, a Cloudflare wall, or a selector
miss just leaves the supervisor row untouched and logs a warning. Supervisors that
already have an email (e.g. from SGSSS) are skipped unless `--refresh`.

`harvest_from_projects()` is the complementary first hop: it mines the *studentship's
own detail/project page* (and links on it) for a supervisor name, email and profile URL.
Many adverts (notably jobs.ac.uk descriptions) embed the supervisor's email as a mailto
that the listing-level parser doesn't capture; DTP project pages name the lead
supervisor under a "Supervisors" heading. Email assignment is conservative — we only
attach an email when it plausibly belongs to a named supervisor (surname match, or a
single personal contact on the page) — so a wrong shared mailbox is never recorded as a
supervisor's contact. Run `enrich-supervisors` afterwards to fill expertise from any
profile URLs the harvest records.
"""
from __future__ import annotations

import re
from typing import Any

from selectolax.parser import HTMLParser

from ..config import settings, universities_seed
from . import store
from .http_client import HttpClient
from .llm import LLMClient, llm_client
from .llm_extract import extract_supervisor_profile
from .log import log_error, log_warning

# Heading text we treat as introducing a research-interests block.
_INTEREST_HEADINGS = (
    "research interests", "research interest", "research areas",
    "research area", "research topics", "research interests and expertise",
    "expertise", "research expertise", "research summary", "research themes",
)

_RATE = 3.0  # be polite to institutional staff servers

# Lazy-initialized LLM client for supervisor profile extraction.
_LLM_UNSET = object()
_llm_client: LLMClient | None | object = _LLM_UNSET


def _get_llm() -> LLMClient | None:
    global _llm_client
    if _llm_client is _LLM_UNSET:
        _llm_client = llm_client()
    return _llm_client  # type: ignore[return-value]


def _llm_enabled_unis() -> set[str]:
    """Names of universities with per-entry ``llm_extract: true``."""
    return {
        u["name"]
        for u in universities_seed().get("universities", [])
        if u.get("llm_extract")
    }


def _llm_globally_enabled_for_supervisors() -> bool:
    return bool(settings().get("llm", {}).get("extract_supervisors", False))


def _llm_enabled_for(uni_name: str | None, enabled_set: set[str]) -> bool:
    if _get_llm() is None:
        return False
    if _llm_globally_enabled_for_supervisors():
        return True
    return uni_name in enabled_set


async def enrich_all(refresh: bool = False) -> int:
    """Enrich supervisors from their profile pages. Returns the count updated."""
    conn = store.connect()
    try:
        candidates = conn.execute(
            """
            SELECT sup.id, sup.name, sup.profile_url, sup.university_id,
                   COALESCE(u.name,
                     (SELECT s.university_name FROM studentships s
                      WHERE s.supervisor_id = sup.id AND s.university_name IS NOT NULL
                      LIMIT 1)) AS university_name
            FROM supervisors sup
            LEFT JOIN universities u ON u.id = sup.university_id
            WHERE sup.profile_url IS NOT NULL AND sup.profile_url != ''
              AND (:refresh = 1 OR sup.email IS NULL OR sup.expertise IS NULL)
            """,
            {"refresh": 1 if refresh else 0},
        ).fetchall()
    finally:
        conn.close()

    if not candidates:
        return 0

    # name -> profile_selectors block
    by_name = {u["name"]: (u.get("profile_selectors") or {}) for u in universities_seed().get("universities", [])}
    llm_unis = _llm_enabled_unis()

    enriched = 0
    conn = store.connect()
    try:
        async with HttpClient(refresh=refresh, default_rate=_RATE) as client:
            for row in candidates:
                url = row["profile_url"]
                uni_name = row["university_name"]
                selectors = by_name.get(uni_name or "", {})
                use_llm = _llm_enabled_for(uni_name, llm_unis)
                try:
                    status, html = await client.fetch_text(url, rate=_RATE)
                except PermissionError:
                    log_warning("enrich skip: robots disallow", context={"url": url})
                    continue
                except Exception as e:  # noqa: BLE001
                    log_error("enrich skip: fetch failed", context={"url": url, "supervisor": row["name"]}, exc=e)
                    continue
                if status != 200 or not html:
                    continue
                tree = HTMLParser(html)
                # Confirm this page is actually the supervisor's profile (not a stray
                # external link jobs.ac.uk mis-identified). Their surname should appear
                # in the page heading/title; if not, skip enrichment entirely.
                if not _page_matches_supervisor(tree, selectors, row["name"]):
                    continue
                email, expertise = await _extract(
                    tree, selectors,
                    use_llm=use_llm,
                    supervisor_name=row["name"],
                    profile_url=url,
                )
                if not email and not expertise:
                    continue
                # Persist; COALESCE keeps any pre-existing non-null value.
                conn.execute(
                    """UPDATE supervisors SET email=COALESCE(?, email),
                       expertise=COALESCE(?, expertise), last_seen=?
                       WHERE id=?""",
                    (email, expertise, store._now(), row["id"]),
                )
                enriched += 1
                if enriched % 10 == 0:
                    conn.commit()
        conn.commit()
    finally:
        conn.close()
    return enriched


async def _extract(
    tree: HTMLParser,
    selectors: dict,
    *,
    use_llm: bool = False,
    supervisor_name: str | None = None,
    profile_url: str | None = None,
) -> tuple[str | None, str | None]:
    if use_llm:
        email, expertise = await _extract_with_llm(tree, supervisor_name, profile_url or "")
        if email or expertise:
            return email, expertise
    email = _extract_email(tree, selectors.get("email_css"))
    expertise = _extract_expertise(tree, selectors.get("expertise_css"))
    return email, expertise


def _clean_text_for_llm(tree: HTMLParser) -> str:
    """Return visible page text suitable for an LLM prompt."""
    body = tree.body
    if body is None:
        return ""
    # Remove script/style/noscript/svg so they don't bloat the prompt.
    for tag in ("script", "style", "noscript", "svg", "iframe"):
        for node in body.css(tag):
            node.remove()
    return re.sub(r"\s+", " ", body.text(separator="\n", strip=True) or "")


def _as_str(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


async def _llm_profile_result(tree: HTMLParser, supervisor_name: str, profile_url: str) -> dict[str, Any] | None:
    """Run the LLM supervisor-profile extractor and return the raw result dict."""
    llm = _get_llm()
    if llm is None:
        return None
    text = _clean_text_for_llm(tree)
    if not text:
        return None
    try:
        result = await extract_supervisor_profile(
            llm, text, profile_url, supervisor_name, max_chars=8000
        )
    except Exception as e:  # noqa: BLE001
        log_error(
            "Supervisor enrichment LLM extraction failed",
            context={"supervisor": supervisor_name, "url": profile_url},
            exc=e,
        )
        return None
    if not isinstance(result, dict):
        return None
    return result


async def _extract_with_llm(tree: HTMLParser, supervisor_name: str | None, profile_url: str) -> tuple[str | None, str | None]:
    if not supervisor_name:
        return None, None
    result = await _llm_profile_result(tree, supervisor_name, profile_url)
    if result is None:
        return None, None
    if result.get("profile_confidence") == "low":
        return None, None

    email = result.get("email")
    if email and _is_generic_mailbox(email):
        email = None

    expertise = result.get("expertise")
    if expertise:
        expertise = _clean(expertise, 1000)

    return email, expertise


def _page_matches_supervisor(
    tree: HTMLParser, selectors: dict, supervisor_name: str | None
) -> bool:
    """True if the page's heading/title contains the supervisor's surname.

    Guards against jobs.ac.uk mis-identifying a non-profile external link as a
    supervisor profile: a real staff page names the person at the top, so a stray
    page (another org's site, an anchor whose text is "here"/a URL) won't match.
    """
    surname = _surname(supervisor_name)
    if not surname:
        return False
    name_text = ""
    css = selectors.get("name_css") if selectors else None
    if css:
        for sel in css.split(","):
            node = tree.css_first(sel.strip())
            if node is not None and (node.text(strip=True) or "").strip():
                name_text = node.text(strip=True)
                break
    if not name_text:
        h1 = tree.css_first("h1")
        if h1 is not None:
            name_text = h1.text(strip=True) or ""
    if not name_text:
        title = tree.css_first("title")
        if title is not None:
            name_text = title.text(strip=True) or ""
    if not name_text:
        return False
    return surname.lower() in name_text.lower()


def _extract_email(tree: HTMLParser, css: str | None) -> str | None:
    """First plausible *personal* supervisor mailto on the page.

    Shared mailboxes (admissions/enquiries/office/research-degrees/webteam/...) are
    rejected outright — recording one as a supervisor email would mislead the user
    into mailing a general office. We return None rather than fall back to a generic
    address; supervisor_name + profile_url remain available.
    """
    nodes = tree.css(css) if css else tree.css("a[href^='mailto:']")
    for a in nodes:
        href = a.attributes.get("href", "") or ""
        if not href.lower().startswith("mailto:"):
            continue
        addr = href[len("mailto:"):].split("?")[0].strip()
        if "@" not in addr:
            continue
        if _is_generic_mailbox(addr):
            continue
        return addr
    return None


def _is_generic_mailbox(addr: str) -> bool:
    """True for shared/institutional mailboxes, by substring match on local-part tokens."""
    local = addr.split("@", 1)[0].lower()
    tokens = {t for t in local.replace("-", ".").replace("_", ".").split(".") if t}
    # Substring roots that signal a shared mailbox, not a person.
    roots = (
        "admission", "enquir", "office", "admin", "postgrad", "postgraduate",
        "doctoral", "research-degree", "school", "college", "fees", "feeassess",
        "assessment", "finance", "registry", "clerk", "webteam", "web-team",
        "editor", "redaktor", "contact", "info", "support", "noreply", "no-reply",
        "secretary", "team", "pgr", "grad", "helpdesk", "degree",
        "award", "scholarship", "studentship", "studentships-office",
    )
    for tok in tokens:
        for r in roots:
            if r in tok:
                return True
    return False


def _extract_expertise(tree: HTMLParser, css: str | None) -> str | None:
    """Research-interest text via per-uni selector, then class/id heuristics, then headings."""
    if css:
        for sel in css.split(","):
            node = tree.css_first(sel.strip())
            if node is not None:
                txt = node.text(separator=" ", strip=True).strip()
                if len(txt) > 5:
                    return _clean(txt, 1000)
    # Class/id heuristic.
    for node in tree.css(
        "[class*='research-interest'], [class*='research_interest'],"
        "[class*='research-area'], [class*='research_area'],"
        "[id*='research-interest'], [id*='research_area'],"
        "[class*='expertise']"
    ):
        txt = node.text(separator=" ", strip=True).strip()
        if len(txt) > 5:
            return _clean(txt, 1000)
    # Heading + following siblings.
    for h in tree.css("h2,h3,h4,dt,strong,b"):
        ht = (h.text(strip=True) or "").strip().lower().rstrip(":")
        if not ht or not any(k in ht for k in _INTEREST_HEADINGS):
            continue
        parts: list[str] = []
        sib = getattr(h, "next", None)
        guard = 0
        while sib is not None and guard < 20:
            tag = getattr(sib, "tag", None)
            if tag in {"h2", "h3", "h4", "dt"}:
                break
            txt = sib.text(separator=" ", strip=True) if hasattr(sib, "text") else ""
            if txt and txt.strip():
                parts.append(txt.strip())
            sib = getattr(sib, "next", None)
            guard += 1
        if parts:
            return _clean(" ".join(parts), 1000)
    return None


def _clean(text: str, limit: int) -> str:
    """Collapse whitespace and cap length."""
    out = " ".join(text.split())
    return out[:limit]

# --- Project/detail-page harvest -------------------------------------------------

# "Professor Cock van Oosterhout", "Dr Dorothee Bakker", "Ms Mary O'Brien", "Prof. Cristina Tealdi".
_NAME_RE = re.compile(
    r"\b(Professor|Prof|Dr|Ms|Mr|Mrs|Miss)\.?\s+"
    r"([A-Z][A-Za-z.'\-]+(?:\s+(?:[A-Z][A-Za-z.'\-]+|van|de|von|der|la|du|le|den|da|di|del|della|bin|al|el|ibn|ten|ter))*)"
    r"(?:\s+[A-Z][A-Za-z.'\-]+)?",  # tolerate one extra capitalised token (middle name)
)
# Matches "supervisor", "supervisors", "supervisory", "supervisory team", etc.
_SUPERVISOR_WORD = re.compile(r"supervis(?:ors?|ory|er)", re.IGNORECASE)
# Surname particles we strip when deriving a surname for email matching.
_PARTICLES = {
    "van", "de", "von", "der", "la", "du", "le", "den", "da", "di", "del",
    "della", "bin", "al", "el", "ibn", "ten", "ter", "y",
}

_HARVEST_RATE = 3.0


async def harvest_from_projects(refresh: bool = False) -> int:
    """Mine each studentship's detail page for supervisor name/email/profile URL.

    Targets studentships whose linked supervisor (if any) has no email, or which have
    no supervisor at all. Re-fetches are cache-served where possible (jobs.ac.uk adverts
    are already cached), so the first run pays only for DTP detail pages not yet fetched.
    Returns the number of studentships whose supervisor record was created or updated.
    """
    conn = store.connect()
    try:
        rows = conn.execute(
            """
            SELECT s.id AS sid, s.project_url, s.university_name, s.supervisor_id,
                   sup.email AS sup_email, sup.name AS sup_name, sup.profile_url AS sup_profile
            FROM studentships s
            LEFT JOIN supervisors sup ON sup.id = s.supervisor_id
            WHERE (s.supervisor_id IS NULL OR sup.email IS NULL)
              AND s.project_url IS NOT NULL AND s.project_url != ''
            """,
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        return 0

    updated = 0
    conn = store.connect()
    try:
        async with HttpClient(refresh=refresh, default_rate=_HARVEST_RATE) as client:
            for row in rows:
                url = row["project_url"]
                # Only HTML detail pages; skip raw PDFs (handled by the PDF source).
                if url.lower().endswith(".pdf"):
                    continue
                try:
                    status, html = await client.fetch_text(url, rate=_HARVEST_RATE)
                except PermissionError:
                    log_warning("harvest skip: robots disallow", context={"url": url})
                    continue
                except Exception as e:  # noqa: BLE001
                    log_error("harvest skip: fetch failed", context={"url": url}, exc=e)
                    continue
                if status != 200 or not html:
                    continue
                name, email, profile_url = _harvest_from_html(html, url)
                if not name and not email and not profile_url:
                    continue
                existing_id = row["supervisor_id"]
                now = store._now()
                if existing_id:
                    # Refine the already-linked supervisor in place; never duplicate it.
                    conn.execute(
                        """UPDATE supervisors SET email=COALESCE(?, email),
                           profile_url=COALESCE(?, profile_url), last_seen=? WHERE id=?""",
                        (email, profile_url, now, existing_id),
                    )
                    updated += 1
                else:
                    # No supervisor linked yet — only create one if we have a name.
                    final_name = name or row["sup_name"]
                    if not final_name:
                        continue
                    from .models import Supervisor

                    uid = store.resolve_university_id(conn, row["university_name"] or "")
                    sid_ = store.upsert_supervisor(
                        conn,
                        Supervisor(
                            name=final_name,
                            email=email,
                            profile_url=profile_url or row["sup_profile"],
                            source_url=url,
                        ),
                        university_id=uid,
                    )
                    conn.execute("UPDATE studentships SET supervisor_id=? WHERE id=?", (sid_, row["sid"]))
                    updated += 1
                if updated % 15 == 0:
                    conn.commit()
        conn.commit()
    finally:
        conn.close()
    return updated


def _harvest_from_html(html: str, page_url: str) -> tuple[str | None, str | None, str | None]:
    """Extract (lead_supervisor_name, supervisor_email, supervisor_profile_url) from a detail page."""
    tree = HTMLParser(html)
    names = _harvest_names(tree)
    lead = names[0] if names else None
    emails = _harvest_emails(tree)
    email = _match_email_to_name(emails, lead) if emails else None
    profile_url = _harvest_profile_link(tree, page_url, lead)
    return lead, email, profile_url


def _harvest_names(tree: HTMLParser) -> list[str]:
    """Supervisor names found right after a 'supervisor/supervisory' label or heading."""
    text = tree.body.text(separator=" ", strip=True) if tree.body else ""
    found: list[str] = []
    # Inline form: scan each 'supervisor/supervisory/supervisors' occurrence and take the
    # names in the next ~220 chars. Nav menus ("Supervisors  About…") produce no
    # Dr/Prof names in their window, so they're naturally skipped; the real content
    # occurrence ("supervisory team … will consist of Prof. Cristina Tealdi and Dr …")
    # yields the lead supervisor(s).
    for m in _SUPERVISOR_WORD.finditer(text):
        window = text[m.start(): m.start() + 220]
        for nm in _NAME_RE.finditer(window):
            full = f"{nm.group(1)} {nm.group(2)}".strip()
            if full not in found:
                found.append(full)
            if len(found) >= 3:
                break
        if found:
            break
    # Heading form: a heading whose text is just "Supervisor(s)", followed by name lines.
    if not found:
        for h in tree.css("h1,h2,h3,h4,h5,dt,strong,b,th,li"):
            ht = (h.text(strip=True) or "").strip().lower().rstrip(":")
            if ht not in ("supervisor", "supervisors", "project supervisor(s)", "project supervisors"):
                continue
            block: list[str] = []
            sib = getattr(h, "next", None)
            guard = 0
            while sib is not None and guard < 25:
                tag = getattr(sib, "tag", None)
                if tag in {"h1", "h2", "h3", "h4", "h5", "dt"}:
                    break
                t = sib.text(separator=" ", strip=True) if hasattr(sib, "text") else ""
                if t and t.strip():
                    block.append(t.strip())
                sib = getattr(sib, "next", None)
                guard += 1
            for nm in _NAME_RE.finditer(" ".join(block)):
                full = f"{nm.group(1)} {nm.group(2)}".strip()
                if full not in found:
                    found.append(full)
            if found:
                break
    return found


def _harvest_emails(tree: HTMLParser) -> list[str]:
    """All personal (non-generic) mailto addresses on the page, in order."""
    out: list[str] = []
    seen: set[str] = set()
    for a in tree.css("a[href^='mailto:']"):
        href = a.attributes.get("href", "") or ""
        addr = href[len("mailto:"):].split("?")[0].strip()
        if "@" not in addr or _is_generic_mailbox(addr) or addr in seen:
            continue
        seen.add(addr)
        out.append(addr)
    return out


def _match_email_to_name(emails: list[str], name: str | None) -> str | None:
    """Pick the email that belongs to the named supervisor; fall back to a sole contact."""
    if not emails:
        return None
    surname = _surname(name)
    if surname:
        sl = surname.lower()
        for addr in emails:
            local = addr.split("@", 1)[0].lower()
            # surname as a dotted/hyphenated token, or as a substring of a token.
            tokens = {t for t in local.replace("-", ".").replace("_", ".").split(".") if t}
            if sl in tokens or any(sl in t for t in tokens):
                return addr
    # Single personal contact on the page — likely the supervisor.
    if len(emails) == 1:
        return emails[0]
    return None


def _harvest_profile_link(tree: HTMLParser, page_url: str, name: str | None) -> str | None:
    """A link to a supervisor's staff/profile page: text is their name, or href is a people/staff path near a 'supervisor' label."""
    surname = _surname(name)
    for a in tree.css("a"):
        href = a.attributes.get("href", "") or ""
        text = (a.text(strip=True) or "").strip()
        if not href or not href.startswith("http"):
            continue
        # Link text is the supervisor's full name or contains their surname.
        if name and (text.strip().lower() == name.lower() or (surname and surname.lower() in text.lower())):
            if _looks_like_profile(href, text):
                return href
    # Fallback: any link whose href looks like a people/staff/profile page.
    for a in tree.css("a"):
        href = a.attributes.get("href", "") or ""
        text = (a.text(strip=True) or "").strip()
        if href.startswith("http") and _looks_like_profile(href, text) and re.match(r"(Prof|Dr|Professor|Ms|Mr|Mrs)\s+[A-Z]", text):
            return href
    return None


def _looks_like_profile(href: str, text: str) -> bool:
    if not text or len(text) > 80:
        return False
    low = href.lower()
    return any(seg in low for seg in ("/people/", "/staff/", "/profile/", "/person/", "/profiles/"))


def _surname(name: str | None) -> str | None:
    """Last capitalised token of a supervisor name, ignoring lowercase particles/titles.

    Keeps apostrophe/hyphen surnames (O'Brien, Lloyd-George) by testing the
    alpha content of the token after stripping those characters.
    """
    if not name:
        return None
    tokens = [t.strip(".,'") for t in name.split()]
    drop = {"dr", "prof", "professor", "mr", "mrs", "ms", "miss", "sir", "dame"}
    caps = []
    for t in tokens:
        core = t.replace("-", "").replace("'", "")
        if (
            t.lower() not in drop
            and t.lower() not in _PARTICLES
            and t[:1].isupper()
            and core.isalpha()
            and len(core) > 1
        ):
            caps.append(t)
    return caps[-1] if caps else None


# --- Name + email repair for garbage supervisor names --------------------------

_PERSON_TITLE_RE = re.compile(
    r"^(Professor|Prof|Dr|Ms|Mr|Mrs|Miss)\.?\s+[A-Z][A-Za-z.'\-]+(?:\s+[A-Z][A-Za-z.'\-]+){0,2}$"
)
_PERSON_TWO_RE = re.compile(r"^[A-Z][a-z'\-]+(?:\s+[A-Z][a-z'\-]+){1,3}$")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def _looks_like_person_name(text: str | None) -> bool:
    if not text:
        return False
    t = text.strip().strip(",").strip()
    if not t or len(t) > 60 or "@" in t or "/" in t or t.lower() in {"here", "apply", "contact"}:
        return False
    return bool(_PERSON_TITLE_RE.match(t) or _PERSON_TWO_RE.match(t))


def _clean_email(addr: str | None) -> str | None:
    """Pull a clean email out of a mailto string that may carry trailing junk
    (e.g. 'fabio.scenini@manchester.ac.uk.%20Please')."""
    if not addr:
        return None
    m = _EMAIL_RE.search(addr)
    return m.group(0) if m else None


def _name_from_email(addr: str | None) -> str | None:
    """'masoud.babaei@...' -> 'Masoud Babaei'; only for firstname.lastname local-parts."""
    clean = _clean_email(addr)
    if not clean:
        return None
    local = clean.split("@", 1)[0]
    parts = [p for p in re.split(r"[._\-]+", local) if p]
    if len(parts) != 2 or any(len(p) < 2 or not p.isalpha() for p in parts):
        return None
    return f"{parts[0].capitalize()} {parts[1].capitalize()}"


async def repair_supervisor_names(refresh: bool = False) -> dict[str, int]:
    """Recover real supervisor names where the source grabbed a non-person anchor.

    For every supervisor whose stored name doesn't look like a person:
      * if their profile_url is a staff page, fetch it and take the page's heading
        as the name (also re-extract email/expertise);
      * else if they have a firstname.lastname email, derive the name from it;
      * else drop the supervisor and unlink its studentships (no usable info).

    Also cleans malformed emails (trailing '.%20Please' etc.) on all supervisors.
    Returns a summary dict.
    """
    conn = store.connect()
    try:
        rows = conn.execute(
            "SELECT id, name, email, profile_url, university_id FROM supervisors"
        ).fetchall()
    finally:
        conn.close()

    renamed = cleaned_email = deleted = 0
    to_delete: list[int] = []
    updates: list[tuple] = []  # (name, email, expertise, last_seen, id)

    async with HttpClient(refresh=refresh, default_rate=_RATE) as client:
        for row in rows:
            sid = row["id"]
            # Always clean malformed emails first.
            email = _clean_email(row["email"]) or row["email"]
            new_email = email if email != row["email"] else None
            new_name: str | None = None
            new_exp: str | None = None

            if _looks_like_person_name(row["name"]):
                # Just persist an email cleaning if needed.
                if new_email is not None:
                    updates.append((row["name"], new_email, None, store._now(), sid))
                    cleaned_email += 1
                continue

            # Garbage name — try to recover.
            profile_url = row["profile_url"] or ""
            if profile_url and _looks_like_profile(profile_url, "x"):
                try:
                    status, html = await client.fetch_text(profile_url, rate=_RATE)
                except Exception:  # noqa: BLE001  (404/robots/Cloudflare — skip this row)
                    status, html = 0, ""
                if status == 200 and html:
                    tree = HTMLParser(html)
                    cand = None
                    h1 = tree.css_first("h1")
                    if h1 is not None:
                        cand = (h1.text(strip=True) or "").strip()
                    if not _looks_like_person_name(cand):
                        title = tree.css_first("title")
                        cand = (title.text(strip=True) or "").split("|")[0].strip() if title else None
                    if _looks_like_person_name(cand):
                        new_name = cand
                        e, expertise = await _extract(
                            tree, {},
                            use_llm=_llm_globally_enabled_for_supervisors(),
                            supervisor_name=row["name"],
                            profile_url=profile_url,
                        )
                        new_email = _clean_email(e) or new_email
                        new_exp = expertise
                    elif _llm_globally_enabled_for_supervisors():
                        # Last resort: ask the LLM to read the profile heading.
                        result = await _llm_profile_result(tree, row["name"] or "", profile_url)
                        if result:
                            llm_name = _as_str(result.get("name"))
                            if _looks_like_person_name(llm_name):
                                new_name = llm_name
                            llm_email = result.get("email")
                            if llm_email and not _is_generic_mailbox(llm_email):
                                new_email = _clean_email(llm_email) or new_email
                            llm_exp = result.get("expertise")
                            if llm_exp:
                                new_exp = _clean(llm_exp, 1000)
            if new_name is None:
                new_name = _name_from_email(new_email or email)
            if new_name:
                updates.append((new_name, new_email, new_exp, store._now(), sid))
                renamed += 1
                if new_email is not None and new_email != email:
                    cleaned_email += 1
            elif new_email is not None:
                # Have a clean email but no name: at least keep the cleaned email.
                updates.append((row["name"], new_email, None, store._now(), sid))
                cleaned_email += 1
            else:
                to_delete.append(sid)

    conn = store.connect()
    try:
        for name, email, exp, now, sid in updates:
            conn.execute(
                """UPDATE supervisors SET name=?, email=COALESCE(?, email),
                   expertise=COALESCE(?, expertise), last_seen=? WHERE id=?""",
                (name, email, exp, now, sid),
            )
        for sid in to_delete:
            conn.execute("UPDATE studentships SET supervisor_id=NULL WHERE supervisor_id=?", (sid,))
            conn.execute("DELETE FROM supervisors WHERE id=?", (sid,))
            deleted += 1
        conn.commit()
    finally:
        conn.close()
    return {"renamed": renamed, "emails_cleaned": cleaned_email, "deleted": deleted}
