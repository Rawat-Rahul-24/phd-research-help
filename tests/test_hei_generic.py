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
    _is_generic_title,
    _looks_like_project_link,
    _page_looks_like_listing,
)


@pytest.fixture()
def source():
    src = HeiGenericSource(client=None)
    src.max_opportunity_pages = 10
    src.max_funding_info_pages = 10
    src.max_listing_pages = 10
    src.max_pages_per_hei = 100
    src.listing_depth = 1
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
    <p>Application deadline: 31st March 2027</p>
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


def test_discover_pages_finds_opportunities(source):
    src = _source_with_fixture(source, _sample_hei(LISTING_HTML))
    src.listing_depth = 0
    found = _run_sync(src._discover_pages("https://uni.ac.uk/phd", src._fixture_hei, use_llm=False))
    assert sorted(found["opportunities"]) == [
        "https://uni.ac.uk/phd/project/1",
        "https://uni.ac.uk/phd/project/2",
        "https://uni.ac.uk/phd/project/3",
    ]
    assert found["funding_info"] == []


def test_discover_pages_respects_href_hints(source):
    hei = _sample_hei(LISTING_HTML, href_hints=[r"/phd/project/2"])
    src = _source_with_fixture(source, hei)
    src.listing_depth = 0
    found = _run_sync(src._discover_pages("https://uni.ac.uk/phd", src._fixture_hei, use_llm=False))
    assert found["opportunities"] == ["https://uni.ac.uk/phd/project/2"]


def test_discover_pages_caps_at_max(source):
    big_html = "<html><body><ul>" + "".join(
        f'<li><a href="/phd/project/{i}">Project {i}</a></li>'
        for i in range(100)
    ) + "</ul></body></html>"
    hei = _sample_hei(big_html)
    src = _source_with_fixture(source, hei)
    src.listing_depth = 0
    src.max_opportunity_pages = source.max_opportunity_pages
    found = _run_sync(src._discover_pages("https://uni.ac.uk/phd", src._fixture_hei, use_llm=False))
    assert len(found["opportunities"]) == source.max_opportunity_pages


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
    assert s.deadline == "2027-03-31"
    assert s.supervisor_name == "Dr Anna Smith"
    assert s.supervisor_email == "anna.smith@example.ac.uk"
    assert s.apply_url == "https://uni.ac.uk/apply/1"
    assert "Economics" in s.disciplines or "Environmental Economics" in s.disciplines


def test_extract_title_rejects_generic_listing_title():
    html = '<html><head><title>Postgraduate research opportunities A-Z - Uni</title></head><body><h1>Postgraduate research opportunities A-Z</h1><h2>Climate economics PhD studentship</h2></body></html>'
    tree = HTMLParser(html)
    assert _extract_title(tree, site_name="Uni") == "Climate economics PhD studentship"


def test_is_generic_title():
    assert _is_generic_title("Postgraduate research opportunities A-Z")
    assert _is_generic_title("PhD opportunities")
    assert not _is_generic_title("Climate economics PhD studentship")


def test_page_looks_like_listing():
    html = """
    <html><head><title>PhD opportunities</title></head><body>
    <h1>PhD opportunities</h1>
    <ul>
      <li><a href="/phd/1">Project 1</a></li>
      <li><a href="/phd/2">Project 2</a></li>
      <li><a href="/phd/3">Project 3</a></li>
      <li><a href="/phd/4">Project 4</a></li>
      <li><a href="/phd/5">Project 5</a></li>
    </ul>
    </body></html>
    """
    tree = HTMLParser(html)
    text = _extract_clean_text(tree)
    assert _page_looks_like_listing(tree, text, "https://uni.ac.uk/phd", {})


def test_page_looks_like_project():
    tree = HTMLParser(DETAIL_HTML)
    text = _extract_clean_text(tree)
    assert not _page_looks_like_listing(tree, text, "https://uni.ac.uk/phd/project/1", {})


def test_parse_detail_page_rejects_listing_page(source):
    listing_html = """
    <html><head><title>PhD opportunities</title></head><body>
    <h1>PhD opportunities</h1>
    <ul>
      <li><a href="/phd/1">Project 1</a></li>
      <li><a href="/phd/2">Project 2</a></li>
      <li><a href="/phd/3">Project 3</a></li>
      <li><a href="/phd/4">Project 4</a></li>
      <li><a href="/phd/5">Project 5</a></li>
    </ul>
    </body></html>
    """
    hei = {
        "name": "University of X",
        "country": "England",
        "listing_url": "https://uni.ac.uk/phd",
    }
    src = _source_with_fixture(source, hei, detail_html=listing_html)
    s = _run_sync(src._parse_detail_page("https://uni.ac.uk/phd", src._fixture_hei))
    assert s is None


def test_parse_detail_page_skips_out_of_scope_disciplines(source):
    generic_html = """
    <!doctype html>
    <html>
    <head><title>Policy Evaluation PhD - University of X</title></head>
    <body>
      <main>
        <h1>Policy Evaluation PhD studentship</h1>
        <p>Supervisor: Dr Jane Doe</p>
        <p>Funding: Full studentship with stipend £18,000.</p>
        <p>Application deadline: 31st March 2027</p>
        <p>This project evaluates public policy outcomes.</p>
        <p><a href="mailto:jane.doe@example.ac.uk">Email supervisor</a></p>
      </main>
    </body>
    </html>
    """
    hei = {
        "name": "University of X",
        "country": "England",
        "listing_url": "https://uni.ac.uk/phd",
    }
    src = _source_with_fixture(source, hei, detail_html=generic_html)
    s = _run_sync(src._parse_detail_page("https://uni.ac.uk/phd/project/policy", src._fixture_hei))
    assert s is None


def test_parse_detail_page_keeps_unmatched_when_configured(source):
    science_html = """
    <!doctype html>
    <html>
    <head><title>Biochemistry PhD - University of X</title></head>
    <body>
      <main>
        <h1>Biochemistry PhD studentship</h1>
        <p>Supervisor: Dr Jane Doe</p>
        <p>Funding: Full studentship with stipend £18,000.</p>
        <p>Application deadline: 31st March 2027</p>
        <p>This project studies protein crystallisation.</p>
        <p><a href="mailto:jane.doe@example.ac.uk">Email supervisor</a></p>
      </main>
    </body>
    </html>
    """
    hei = {
        "name": "University of X",
        "country": "England",
        "listing_url": "https://uni.ac.uk/phd",
        "keep_unmatched": True,
    }
    src = _source_with_fixture(source, hei, detail_html=science_html)
    s = _run_sync(src._parse_detail_page("https://uni.ac.uk/phd/project/1", src._fixture_hei))
    assert s is not None
    assert s.title == "Biochemistry PhD studentship"


def test_discover_project_urls_follows_nested_listings(source):
    main_listing = """
    <html><head><title>PhD opportunities</title></head><body>
    <h1>PhD opportunities</h1>
    <ul>
      <li><a href="/phd/areas/climate">Climate research</a></li>
      <li><a href="/phd/areas/migration">Migration research</a></li>
    </ul>
    </body></html>
    """
    area_listing = """
    <html><head><title>Postgraduate research opportunities A-Z - Climate</title></head><body>
    <h1>Postgraduate research opportunities A-Z</h1>
    <ul>
      <li><a href="/phd/project/1">Climate economics PhD studentship</a></li>
      <li><a href="/phd/project/2">Environmental policy PhD</a></li>
    </ul>
    </body></html>
    """
    hei = {
        "name": "University of Test",
        "country": "England",
        "listing_url": "https://uni.ac.uk/phd",
        "_pages": {
            "https://uni.ac.uk/phd": main_listing,
            "https://uni.ac.uk/phd/areas/climate": area_listing,
            "https://uni.ac.uk/phd/areas/migration": "",
        },
    }
    src = _source_with_fixture(source, hei)
    src.listing_depth = 1
    src.max_opportunity_pages = 10
    found = _run_sync(src._discover_pages("https://uni.ac.uk/phd", src._fixture_hei, use_llm=False))
    assert sorted(found["opportunities"]) == [
        "https://uni.ac.uk/phd/project/1",
        "https://uni.ac.uk/phd/project/2",
    ]


# -----------------------------------------------------------------------------
# Grouped/accordion pages
# -----------------------------------------------------------------------------

GROUPED_HTML = """
<!doctype html>
<html>
<head><title>PhD opportunities - School of Engineering</title></head>
<body>
  <main>
    <h1>Postgraduate research opportunities</h1>
    <div class="accordion">
      <div class="heading_opener" id="sec-1">
        <h2>Advanced materials for sustainable energy PhD</h2>
      </div>
      <div class="content_opener">
        <p>Supervisor: Prof Sarah Jones</p>
        <p>Funding: Full studentship with stipend £18,000.</p>
        <p>Deadline: 31 March 2027</p>
        <p>This project will develop advanced materials for sustainable energy.</p>
        <p><a href="/apply/1">Apply online</a></p>
      </div>
      <div class="heading_opener" id="sec-2">
        <h2>Robotics for assisted living PhD studentship</h2>
      </div>
      <div class="content_opener">
        <p>Supervisor: Dr Mark Brown</p>
        <p>Funding: Self-funded position.</p>
        <p>Deadline: 15 April 2027</p>
        <p>This PhD will investigate robotics for assisted living.</p>
        <p><a href="/apply/2">Apply online</a></p>
      </div>
      <div class="heading_opener" id="sec-3">
        <h2>Machine learning for climate modelling</h2>
      </div>
      <div class="content_opener">
        <p>Supervisor: Dr Lisa Chen</p>
        <p>Funding: School scholarship covering fees plus stipend.</p>
        <p>Deadline: 1 May 2027</p>
        <p>This research will apply machine learning to climate modelling.</p>
        <p><a href="/apply/3">Apply online</a></p>
      </div>
    </div>
  </main>
</body>
</html>
"""


def test_page_is_grouped_opportunities():
    from phd_search.sources.hei_generic import _page_is_grouped_opportunities

    tree = HTMLParser(GROUPED_HTML)
    text = _extract_clean_text(tree)
    assert _page_is_grouped_opportunities(tree, text, "https://uni.ac.uk/engineering/phd", {})


def test_parse_grouped_page_without_llm(source):
    hei = _sample_hei("")
    hei["name"] = "University of Test"
    hei["keep_unmatched"] = True
    src = _source_with_fixture(source, hei, detail_html=GROUPED_HTML)
    parsed = _run_sync(
        src._parse_detail_page("https://uni.ac.uk/engineering/phd", src._fixture_hei, use_llm=False)
    )
    assert isinstance(parsed, list)
    assert len(parsed) == 3
    titles = {s.title for s in parsed}
    assert "Advanced materials for sustainable energy PhD" in titles
    assert "Robotics for assisted living PhD studentship" in titles
    assert "Machine learning for climate modelling" in titles
    # Each section should get a distinct dedupe hint/fragment.
    hints = {s.dedupe_hint for s in parsed}
    assert len(hints) == 3
    assert all("sec-" in (h or "") for h in hints)


def test_discover_pages_treats_grouped_page_as_opportunity(source):
    src = _source_with_fixture(source, _sample_hei(""), detail_html=GROUPED_HTML)
    src.listing_depth = 0
    found = _run_sync(src._discover_pages("https://uni.ac.uk/engineering/phd", src._fixture_hei, use_llm=False))
    assert found["opportunities"] == ["https://uni.ac.uk/engineering/phd"]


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
    if hei:
        pages = hei.get("_pages") or {}
        if url in pages:
            return pages[url] or None
        if url == hei["listing_url"]:
            return hei.get("_html", "")
    detail = getattr(self, "_fixture_detail", None)
    if detail:
        # Support both the legacy single-project URL pattern and any explicitly
        # parsed detail URL used in grouped-page tests.
        if "/phd/project/1" in url:
            return detail
        if not hei or url != hei.get("listing_url", ""):
            return detail
    return None
