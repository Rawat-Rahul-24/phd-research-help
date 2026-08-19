"""Discipline classifier — maps free text (+ optional slug/tag prior) to canonical fields.

Pure (no I/O) so it can be unit-tested against fixtures.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

from ..config import disciplines_config


def _tokenize(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


@lru_cache(maxsize=1)
def _compiled() -> tuple[list[tuple[str, list[str]]], float, float, str]:
    cfg = disciplines_config()
    fields = [(f["name"], list(f.get("keywords", []))) for f in cfg.get("fields", [])]
    min_conf = float(cfg.get("min_confidence", 0.25))
    prior_conf = float(cfg.get("prior_confidence", 0.35))
    unknown = cfg.get("unknown_field_label", "Other")
    return fields, min_conf, prior_conf, unknown


def classify(text: str, prior_fields: list[str] | None = None) -> list[tuple[str, float]]:
    """Return ranked [(field, confidence)] for the given text.

    Multi-word phrase keywords are matched on the raw lowercased text; single-word
    keywords are matched as tokens. Confidence is a simple matched-keyword ratio.
    Slug/tag priors are added at a lower confidence when no direct hits occur.

    A "direct hit" is a match with confidence above the configured minimum. A weak
    generic hit (e.g. "policy" -> "Social Sciences (generic)" with confidence
    below ``min_confidence``) is therefore treated as no direct hit, so discipline
    priors are still applied.
    """
    fields, min_conf, prior_conf, unknown_label = _compiled()
    if not text:
        return [(unknown_label, 1.0)]
    lower = text.lower()
    tokens = _tokenize(lower)
    word_count = max(len(tokens), 1)

    scored: list[tuple[str, float]] = []
    for name, keywords in fields:
        hits = 0
        for kw in keywords:
            k = kw.lower()
            if " " in k:
                if k in lower:
                    hits += 2  # multi-word phrases weighted higher
            elif k in tokens:
                hits += 1
        if hits:
            conf = min(1.0, hits / max(word_count * 0.15, 3.0))
            scored.append((name, round(conf, 3)))

    # Drop sub-threshold generic/unknown hits before deciding whether priors are
    # needed. A weak "policy" -> "Social Sciences (generic)" hit should not
    # block discipline priors from being applied.
    scored = [(n, c) for n, c in scored if c >= min_conf]

    # Priors are a fallback signal: add them when there are no *specific* direct
    # hits — the slug/tag we reached the advert through is a stronger field signal
    # than a weak generic/unknown-keyword match.
    unknown_or_generic = {unknown_label, "Social Sciences (generic)"}
    specific = [n for n, _ in scored if n not in unknown_or_generic]
    if not specific and prior_fields:
        scored = [(n, c) for n, c in scored if n not in unknown_or_generic]
        for f in prior_fields:
            scored.append((f, prior_conf))

    scored.sort(key=lambda x: x[1], reverse=True)
    if not scored:
        scored = [(unknown_label, 1.0)]
    return scored


def discipline_fields() -> list[tuple[str, list[str]]]:
    _compiled.cache_clear()
    return _compiled()[0]


def unknown_field_label() -> str:
    """Return the configured label for text that matches no discipline keyword."""
    return _compiled()[3]


def slug_prior(slug: str) -> list[str]:
    """Return canonical-field priors for a jobs.ac.uk discipline slug."""
    cfg: dict[str, Any] = disciplines_config()
    return cfg.get("jobs_acuk_slug_map", {}).get(slug, [])


def tag_prior(tag: str) -> list[str]:
    """Return canonical-field priors for a FindAPhD discipline tag."""
    cfg: dict[str, Any] = disciplines_config()
    return cfg.get("findaphd_tag_map", {}).get(tag, [])