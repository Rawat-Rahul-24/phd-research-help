"""Tests for the jobs.ac.uk JSON-LD / description parser against a saved fixture (no network)."""
import json
from pathlib import Path

from phd_search.sources.jobsacuk import (
    _detect_funding_status,
    _extract_advert_links,
    _extract_jsonld,
    _iso_from_datetime,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "jobsacuk_advert.json"


def test_extract_jsonld_from_fixture():
    data = json.loads(FIXTURE.read_text())
    html = data["body"]
    obj = _extract_jsonld(html)
    assert obj is not None
    assert obj.get("@type") == "JobPosting"
    assert obj["title"]
    assert obj["hiringOrganization"]["name"] == "Heriot-Watt University"


def test_iso_from_datetime():
    assert _iso_from_datetime("2026-07-30T00:00:00+00:00") == "2026-07-30"
    assert _iso_from_datetime(None) is None


def test_detect_funding_status():
    assert _detect_funding_status("This is a fully funded studentship") == "Fully funded"
    assert _detect_funding_status("fees and stipend provided") == "Fees + stipend"
    assert _detect_funding_status("no money info here") is None


def test_extract_advert_links():
    html = """
    <a href="/job/DSB112/edinburgh-business-school">Edinburgh</a>
    <a href="/job/feedback/x">feedback</a>
    <a href="/about">About</a>
    """
    links = _extract_advert_links(html, "https://www.jobs.ac.uk")
    assert links == ["https://www.jobs.ac.uk/job/DSB112/edinburgh-business-school"]