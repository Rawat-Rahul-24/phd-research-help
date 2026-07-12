"""Tests for the discipline classifier (pure, no I/O)."""
from phd_search.core import classifier


def setup_function(_):
    classifier._compiled.cache_clear()


def test_direct_keyword_hit():
    res = classifier.classify("PhD in migration studies and refugee displacement")
    names = [n for n, _ in res]
    assert "Migration Studies" in names


def test_no_direct_hit_uses_priors():
    res = classifier.classify("a computational model of x", prior_fields=["Economics"])
    names = [n for n, _ in res]
    assert names == ["Economics"]


def test_priors_not_added_when_direct_hit_exists():
    res = classifier.classify(
        "migration and refugee displacement",
        prior_fields=["Human Geography", "Migration Studies", "Development Studies"],
    )
    names = [n for n, _ in res]
    assert "Migration Studies" in names
    # Noisy priors should NOT all appear just because a slug suggested them.
    assert "Human Geography" not in names


def test_empty_text_returns_generic():
    res = classifier.classify("")
    assert res == [("Social Sciences (generic)", 1.0)]


def test_multiple_fields():
    res = classifier.classify("environmental economics and carbon pricing policy")
    names = [n for n, _ in res]
    assert "Environmental Economics" in names


def test_slug_prior_returns_list():
    assert "Economics" in classifier.slug_prior("economics")