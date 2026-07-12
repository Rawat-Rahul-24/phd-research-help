"""Tests for the generic HEI scraper."""
from __future__ import annotations

import pytest
from selectolax.parser import HTMLParser

from phd_search.sources.hei_generic import (
    HeiGenericSource,
    _extract_apply_url,
    _extract_clean_text,
    _extract_deadline,
    _extract_funding,
    _extract_supervisor,
    _extract_title,
    _looks_like_project_link,
)


@pytest.fixture()
def source():
    src = HeiGenericSource(client=None)
    src.max_detail_pages = 10
    return src


LISTING_HTML = """
<!doctype html>
<html>
<head><title>PhD opportunities</title></head>
<body>
  <nav><a href="/">Home</a><a href="/about">About</a></nav>
  <main>
    <h1>PhD opportunities</h1>
    <ul>
      <li><a href="/phd/project/1">Climate economics PhD studentship</a></li>
      <li><a href="/phd/project/2">Migration and development doctoral project</a></li>
      <li><a href="/phd/project/3">Sustainable heritage funded studentship</a></li>
      <li><a href="/research">Research overview</a></li>
      <li><a href="https://external.example.com/job">External job</a></li>
    </ul>
  </main>
  <footer>Copyright 2026</footer>
</body>
</html>
"""


DETAIL_HTML = """
<!doctype html>
<html>
<head><title>Climate economics PhD - University of X</title></head>
<body>
  <header><nav>Home / Study / PhD</nav></header>
  <main class="content">
    <h1>Climate economics PhD studentship</h1>
    <p>Supervisor: Dr Anna Smith</p>
    <p>Funding: Full studentship with a stipend of £18,000 per year plus tuition fees.</p>
    <p>Application deadline: 31st March 2026</p>
    <p>This project will investigate the economics of climate adaptation.</p>
    <p><a href="mailto:anna.smith@example.ac.uk">Email supervisor</a></p>
    <p><a href="/apply/1" class="apply">Apply online</a></p>
  </main>
  <footer>Footer text</footer>
</body>
</html>
"""


def test_looks_like_project_link(source):
    assert _looks_like_project_link("PhD studentship", "/phd/1", [])
    assert _looks_like_project_link("Migration doctoral project", "/project/2", [])
    assert _looks_like_project_link("Research overview", "/research", []) is False
    assert _looks_like_project_link("Home", "/", []) is False


def test_looks_like_project_link_with_href_hints(source):
    hints = [r"/phd/project/"]
    assert _looks_like_project_link("PhD studentship", "/phd/project/1", hints)
    assert _looks_like_project_link("PhD studentship", "/phd/other/1", hints) is False


def test_discover_detail_urls(source):
    src = _source_with_fixture(source, _sample_hei(LISTING_HTML))
    found = _run_sync(src._discover_detail_urls("https://uni.ac.uk/phd", src._fixture_hei))
    assert sorted(found) == [
        "https://uni.ac.uk/phd/project/1",
        "https://uni.ac.uk/phd/project/2",
        "https://uni.ac.uk/phd/project/3",
    ]


def test_discover_detail_urls_respects_href_hints(source):
    hei = _sample_hei(LISTING_HTML, href_hints=[r"/phd/project/2"])
    src = _source_with_fixture(source, hei)
    found = _run_sync(src._discover_detail_urls("https://uni.ac.uk/phd", src._fixture_hei))
    assert found == ["https://uni.ac.uk/phd/project/2"]


def test_discover_detail_urls_caps_at_max(source):
    big_html = "<html><body><ul>" + "".join(
        f'<li><a href="/phd/project/{i}">Project {i}</a></li>'
        for i in range(100)
    ) + "</ul></body></html>"
    hei = _sample_hei(big_html)
    src = _source_with_fixture(source, hei)
    found = _run_sync(src._discover_detail_urls("https://uni.ac.uk/phd", src._fixture_hei))
    assert len(found) == source.max_detail_pages


def test_extract_title():
    tree = HTMLParser(DETAIL_HTML)
    assert _extract_title(tree) == "Climate economics PhD studentship"


def test_extract_clean_text_strips_boilerplate():
    tree = HTMLParser(DETAIL_HTML)
    text = _extract_clean_text(tree)
    assert "Climate economics PhD studentship" in text
    assert "Footer text" not in text
    assert "Home / Study / PhD" not in text
    assert "Dr Anna Smith" in text


def test_extract_deadline():
    text = "Application deadline: 31st March 2026. Start date: September 2026."
    assert _extract_deadline(text) == "2026-03-31"


def test_extract_deadline_various_formats():
    assert _extract_deadline("Deadline 2026-04-15") == "2026-04-15"
    assert _extract_deadline("Closing date: 15/04/2026") == "2026-04-15"
    assert _extract_deadline("Apply by 1 June 2026") == "2026-06-01"


def test_extract_deadline_rejects_start_date():
    text = "Start date: 1 September 2026. Deadline: None specified."
    assert _extract_deadline(text) is None


def test_extract_funding():
    status, amount = _extract_funding("Funded PhD with stipend of £18,000 per year")
    assert status == "Funded"
    assert amount == "£18000"


def test_extract_funding_self_funded():
    status, amount = _extract_funding("This is a self-funded position")
    assert status == "Self-funded"
    assert amount is None


def test_extract_funding_none():
    assert _extract_funding("We welcome applications") == (None, None)


def test_extract_supervisor():
    tree = HTMLParser(DETAIL_HTML)
    name, email = _extract_supervisor(_extract_clean_text(tree), tree)
    assert name == "Dr Anna Smith"
    assert email == "anna.smith@example.ac.uk"


def test_extract_apply_url():
    tree = HTMLParser(DETAIL_HTML)
    assert _extract_apply_url(tree, "https://uni.ac.uk/") == "https://uni.ac.uk/apply/1"


def test_parse_detail_page(source):
    hei = {
        "name": "University of X",
        "country": "England",
        "listing_url": "https://uni.ac.uk/phd",
        "funding_source": "UoX scholarship",
    }
    src = _source_with_fixture(source, hei, detail_html=DETAIL_HTML)
    s = _run_sync(src._parse_detail_page("https://uni.ac.uk/phd/project/1", src._fixture_hei))
    assert s is not None
    assert s.title == "Climate economics PhD studentship"
    assert s.university_name == "University of X"
    assert s.country == "England"
    assert s.funding_status == "Funded"
    assert s.funding_amount == "£18000"
    assert s.deadline == "2026-03-31"
    assert s.supervisor_name == "Dr Anna Smith"
    assert s.supervisor_email == "anna.smith@example.ac.uk"
    assert s.apply_url == "https://uni.ac.uk/apply/1"
    assert "Economics" in s.disciplines or "Environmental Economics" in s.disciplines


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------

def _sample_hei(html: str, *, href_hints: list[str] | None = None) -> dict:
    hei = {
        "name": "University of Test",
        "country": "England",
        "listing_url": "https://uni.ac.uk/phd",
        "_html": html,
    }
    if href_hints:
        hei["href_hints"] = href_hints
    return hei


def _run_sync(coro):
    import asyncio
    return asyncio.get_event_loop().run_until_complete(coro)


def _source_with_fixture(source, hei, *, detail_html: str | None = None):
    source._fixture_hei = hei
    source._fixture_detail = detail_html
    source._fetch_html = _fake_fetch_html.__get__(source, HeiGenericSource)
    return source


async def _fake_fetch_html(self: HeiGenericSource, url: str) -> str | None:
    hei = getattr(self, "_fixture_hei", None)
    if hei and url == hei["listing_url"]:
        return hei["_html"]
    detail = getattr(self, "_fixture_detail", None)
    if detail and "/phd/project/1" in url:
        return detail
    return None
