"""Tests for normalization and dedupe keys."""
from phd_search.core.normalize import dedupe_key, fuzzy_match, normalize


def test_normalize_strips_punctuation_and_stopwords():
    assert normalize("PhD Studentship in/of THE Geography!") == "geography"


def test_normalize_handles_none():
    assert normalize(None) == ""


def test_dedupe_key_stable():
    k1 = dedupe_key("University of Edinburgh", "Migration and Cities", "Prof Smith", "2026-09-01")
    k2 = dedupe_key("University of Edinburgh", "migration and cities", "prof smith", None)
    assert k1 == k2  # supervisor present, deadline irrelevant


def test_dedupe_key_uses_deadline_when_no_supervisor():
    k1 = dedupe_key("University of Edinburgh", "Migration and Cities", None, "2026-09-01")
    k2 = dedupe_key("University of Edinburgh", "Migration and Cities", None, "2026-09-02")
    assert k1 != k2  # different deadlines -> different projects


def test_fuzzy_match_university_aliases():
    assert fuzzy_match("University of Edinburgh", "Edinburgh")
    assert not fuzzy_match("University of Edinburgh", "Glasgow")