"""String normalization for dedupe keys and fuzzy matching."""
from __future__ import annotations

import hashlib
import re
import unicodedata

_STOPWORDS = {
    "phd", "doctoral", "studentship", "studentships", "funded", "fully",
    "project", "programme", "program", "in", "of", "the", "a", "an",
    "and", "for", "with", "to", "on", "at", "by",
}


def normalize(text: str | None) -> str:
    """Lowercase, strip accents/punctuation, collapse whitespace, drop stopwords."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    s = s.lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    tokens = [t for t in s.split() if t and t not in _STOPWORDS]
    return " ".join(tokens)


def dedupe_key(
    university: str,
    title: str,
    supervisor: str | None,
    deadline: str | None = None,
    extra: str | None = None,
) -> str:
    """Stable dedupe key. Falls back to deadline when supervisor is unknown.

    ``extra`` is an optional disambiguator for cases where several distinct
    opportunities share the same page URL (e.g. a grouped/accordion page).
    """
    norm_uni = normalize(university)
    norm_title = normalize(title)
    norm_sup = normalize(supervisor) if supervisor else ""
    if norm_sup:
        basis = f"{norm_uni}|{norm_title}|{norm_sup}"
    else:
        basis = f"{norm_uni}|{norm_title}|{deadline or ''}"
    if extra:
        basis = f"{basis}|{normalize(extra)}"
    return hashlib.sha1(basis.encode("utf-8")).hexdigest()


def fuzzy_match(a: str, b: str) -> bool:
    """Token-overlap match for university name aliases. ~70% Jaccard threshold."""
    ta, tb = set(normalize(a).split()), set(normalize(b).split())
    if not ta or not tb:
        return False
    overlap = len(ta & tb)
    return overlap / min(len(ta), len(tb)) >= 0.7


def title_norm(title: str) -> str:
    return normalize(title)