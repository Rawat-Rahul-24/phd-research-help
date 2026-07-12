"""Tests for the UKRI opportunity parser (no network)."""
from __future__ import annotations

from phd_search.sources.ukri import (
    _extract_apply_url,
    _extract_opportunity_urls,
    _infer_country,
    _iso_from_closing_date,
    _looks_like_phd,
    _parse_meta,
)

LISTING_HTML = """
<div id="post-1" class="post-1 opportunity type-opportunity status-publish hentry category-nerc funding_type-grant">
  <div class="entry-header">
    <h3 class="entry-title ukri-entry-title">
      <a class="ukri-funding-opp__link" href="https://www.ukri.org/opportunity/uk-international-ocean-drilling/">UK international ocean drilling</a>
    </h3>
  </div>
</div>
<div id="post-2" class="post-2 opportunity type-opportunity status-publish hentry category-nerc funding_type-grant">
  <div class="entry-header">
    <h3 class="entry-title ukri-entry-title">
      <a class="ukri-funding-opp__link" href="/opportunity/nerc-doctoral-training-partnership-2026/">NERC doctoral training partnership 2026</a>
    </h3>
  </div>
</div>
"""

DETAIL_HTML = """
<div class="site-main">
  <h1>Funding opportunity: NERC doctoral training partnership 2026</h1>
  <div class="entry-content">
    <p>Apply for a fully funded PhD studentship in environmental science.</p>
    <p>Open to UK and international applicants.</p>
  </div>
  <dl class="govuk-table opportunity__summary">
    <div class="govuk-table__row">
      <dt class="govuk-table__header opportunity-cells">Opportunity status: </dt>
      <dd class="govuk-table__cell opportunity-cells"><span class="open opportunity-status__flag">Open</span></dd>
    </div>
    <div class="govuk-table__row">
      <dt class="govuk-table__header opportunity-cells">Funders: </dt>
      <dd class="govuk-table__cell opportunity-cells">
        <a class="ukri-funder__link" href="https://www.ukri.org/councils/nerc/">Natural Environment Research Council (NERC)</a>
      </dd>
    </div>
    <div class="govuk-table__row">
      <dt class="govuk-table__header opportunity-cells">Funding type: </dt>
      <dd class="govuk-table__cell opportunity-cells">Grant</dd>
    </div>
    <div class="govuk-table__row">
      <dt class="govuk-table__header opportunity-cells">Total fund: </dt>
      <dd class="govuk-table__cell opportunity-cells">£15,000,000</dd>
    </div>
    <div class="govuk-table__row">
      <dt class="govuk-table__header opportunity-cells">Opening date: </dt>
      <dd class="govuk-table__cell opportunity-cells">1 April 2026 9:00am UK time</dd>
    </div>
    <div class="govuk-table__row">
      <dt class="govuk-table__header opportunity-cells">Closing date: </dt>
      <dd class="govuk-table__cell opportunity-cells">14 July 2026 4:00pm UK time</dd>
    </div>
  </dl>
  <a href="https://funding-service.ukri.org/OPP123/apply/456">Start your application</a>
</div>
"""


def test_extract_opportunity_urls():
    seen: set[str] = set()
    urls = _extract_opportunity_urls(LISTING_HTML, "https://www.ukri.org", seen)
    assert urls == [
        "https://www.ukri.org/opportunity/uk-international-ocean-drilling/",
        "https://www.ukri.org/opportunity/nerc-doctoral-training-partnership-2026/",
    ]


def test_looks_like_phd():
    assert _looks_like_phd("Fully funded PhD studentship")
    assert _looks_like_phd("Doctoral Training Partnership in AI")
    assert _looks_like_phd("CDT in health data science")
    assert not _looks_like_phd("Research grant for ocean drilling")


def test_parse_meta():
    from selectolax.parser import HTMLParser

    tree = HTMLParser(DETAIL_HTML)
    meta = _parse_meta(tree)
    assert meta["opportunity status"] == "Open"
    assert "Natural Environment Research Council (NERC)" in meta["funders"]
    assert meta["funding type"] == "Grant"
    assert meta["total fund"] == "£15,000,000"
    assert meta["closing date"] == "14 July 2026 4:00pm UK time"


def test_iso_from_closing_date():
    assert _iso_from_closing_date("14 July 2026 4:00pm UK time") == "2026-07-14"
    assert _iso_from_closing_date("1 April 2026 9:00am UK time") == "2026-04-01"
    assert _iso_from_closing_date("") is None


def test_infer_country():
    assert _infer_country("based in scotland", "") == "Scotland"
    assert _infer_country("based in belfast", "") == "Northern Ireland"
    assert _infer_country("uk-wide call", "NERC") == "England"


def test_extract_apply_url():
    from selectolax.parser import HTMLParser

    tree = HTMLParser(DETAIL_HTML)
    assert _extract_apply_url(tree, "https://www.ukri.org/opportunity/x/") == "https://funding-service.ukri.org/OPP123/apply/456"
