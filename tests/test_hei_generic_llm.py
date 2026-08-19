"""Tests for LLM integration in the generic HEI scraper."""
from __future__ import annotations

import json
from typing import Any

from phd_search.core.llm import LLMClient
from phd_search.sources.hei_generic import HeiGenericSource


class FakeLLM(LLMClient):
    def __init__(self, response: str):
        super().__init__("fake")
        self.response = response

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> str:
        return self.response


LLM_RESPONSE = json.dumps(
    {
        "title": "LLM-extracted title",
        "description": "LLM summary.",
        "deadline": "2027-05-01",
        "funding_status": "Funded",
        "funding_amount": "£19000",
        "funding_source": "School studentship",
        "supervisor_name": "Dr LLM Supervisor",
        "supervisor_email": "llm.supervisor@example.ac.uk",
        "apply_url": "/apply-llm",
        "disciplines": ["Economics"],
    }
)

DETAIL_HTML = """
<!doctype html>
<html>
<head><title>Heuristic title - University of X</title></head>
<body>
  <main>
    <h1>Heuristic title</h1>
    <p>Supervisor: Dr Heuristic Supervisor</p>
    <p>Funding: Full studentship with a stipend of £18,000 per year plus tuition fees.</p>
    <p>Application deadline: 31st March 2027</p>
    <p>This project will investigate environmental economics and climate economics, using econometric methods to study carbon pricing and climate adaptation policy.</p>
    <p><a href="mailto:heuristic@example.ac.uk">Email supervisor</a></p>
    <p><a href="/apply/1" class="apply">Apply online</a></p>
  </main>
</body>
</html>
"""


async def _fake_fetch_html(self: HeiGenericSource, url: str) -> str | None:
    hei = getattr(self, "_fixture_hei", None)
    if hei and url == hei["listing_url"]:
        return hei.get("_html", "")
    detail = getattr(self, "_fixture_detail", None)
    if detail and url.endswith("/phd/1"):
        return detail
    return None


async def test_llm_fields_override_heuristics():
    source = HeiGenericSource(client=None)
    source._fixture_hei = {
        "name": "University of X",
        "country": "England",
        "listing_url": "https://uni.ac.uk/list",
    }
    source._fixture_detail = DETAIL_HTML
    source._fetch_html = _fake_fetch_html.__get__(source, HeiGenericSource)
    source._llm_client = FakeLLM(LLM_RESPONSE)

    s = await source._parse_detail_page("https://uni.ac.uk/phd/1", source._fixture_hei, use_llm=True)
    assert s is not None
    assert s.title == "LLM-extracted title"
    assert s.deadline == "2027-05-01"
    assert s.funding_amount == "£19000"
    assert s.supervisor_name == "Dr LLM Supervisor"
    assert s.supervisor_email == "llm.supervisor@example.ac.uk"
    assert s.apply_url == "https://uni.ac.uk/apply-llm"
    assert s.raw.get("llm_extracted") is True


async def test_llm_null_values_fall_back_to_heuristics():
    source = HeiGenericSource(client=None)
    source._fixture_hei = {
        "name": "University of X",
        "country": "England",
        "listing_url": "https://uni.ac.uk/list",
    }
    source._fixture_detail = DETAIL_HTML
    source._fetch_html = _fake_fetch_html.__get__(source, HeiGenericSource)
    source._llm_client = FakeLLM('{"title": null, "deadline": null, "supervisor_name": null}')

    s = await source._parse_detail_page("https://uni.ac.uk/phd/1", source._fixture_hei, use_llm=True)
    assert s is not None
    assert s.title == "Heuristic title"
    assert s.deadline == "2027-03-31"
    assert s.supervisor_name == "Dr Heuristic Supervisor"


async def test_llm_disabled_uses_heuristics():
    source = HeiGenericSource(client=None)
    source._fixture_hei = {
        "name": "University of X",
        "country": "England",
        "listing_url": "https://uni.ac.uk/list",
    }
    source._fixture_detail = DETAIL_HTML
    source._fetch_html = _fake_fetch_html.__get__(source, HeiGenericSource)
    source._llm_client = None

    s = await source._parse_detail_page("https://uni.ac.uk/phd/1", source._fixture_hei, use_llm=True)
    assert s is not None
    assert s.title == "Heuristic title"
    assert s.raw.get("llm_extracted") is False


GROUPED_HTML = """
<!doctype html>
<html>
<head><title>PhD opportunities - School of Engineering</title></head>
<body>
  <main>
    <h1>Postgraduate research opportunities</h1>
    <div class="accordion">
      <div class="heading_opener" id="sec-a">
        <h2>Advanced materials PhD</h2>
      </div>
      <div class="content_opener">
        <p>Supervisor: Prof Sarah Jones</p>
        <p>Funding: Full studentship with stipend £18,000.</p>
        <p>Deadline: 31 March 2027</p>
        <p><a href="/apply/1">Apply online</a></p>
      </div>
      <div class="heading_opener" id="sec-b">
        <h2>Robotics PhD studentship</h2>
      </div>
      <div class="content_opener">
        <p>Supervisor: Dr Mark Brown</p>
        <p>Funding: Self-funded position.</p>
        <p>Deadline: 15 April 2027</p>
        <p><a href="/apply/2">Apply online</a></p>
      </div>
    </div>
  </main>
</body>
</html>
"""


async def _fake_fetch_grouped_html(self: HeiGenericSource, url: str) -> str | None:
    if url.endswith("/engineering/phd"):
        return GROUPED_HTML
    return None


async def test_llm_grouped_page_extracts_each_section():
    source = HeiGenericSource(client=None)
    source._fixture_hei = {
        "name": "University of X",
        "country": "England",
        "listing_url": "https://uni.ac.uk/list",
        "keep_unmatched": True,
    }
    source._fetch_html = _fake_fetch_grouped_html.__get__(source, HeiGenericSource)

    # The fake LLM returns different titles for the two sections based on prompt content.
    class SequencedFakeLLM(LLMClient):
        def __init__(self):
            super().__init__("fake")
            self.calls = 0

        async def complete(
            self,
            messages: list[dict[str, str]],
            *,
            json_schema: dict[str, Any] | None = None,
            temperature: float | None = None,
        ) -> str:
            self.calls += 1
            prompt = " ".join(m.get("content", "") for m in messages)
            if "Advanced materials" in prompt:
                return json.dumps({
                    "title": "LLM Advanced materials title",
                    "description": "Section A summary.",
                    "deadline": "2027-03-31",
                    "funding_status": "Funded",
                    "funding_amount": "£18000",
                    "supervisor_name": "Prof Sarah Jones",
                    "supervisor_email": "sarah.jones@example.ac.uk",
                    "apply_url": "/apply-llm/1",
                    "disciplines": ["Engineering"],
                })
            return json.dumps({
                "title": "LLM Robotics title",
                "description": "Section B summary.",
                "deadline": "2027-04-15",
                "funding_status": "Self-funded",
                "supervisor_name": "Dr Mark Brown",
                "supervisor_email": "mark.brown@example.ac.uk",
                "apply_url": "/apply-llm/2",
                "disciplines": ["Engineering"],
            })

    source._llm_client = SequencedFakeLLM()

    parsed = await source._parse_detail_page("https://uni.ac.uk/engineering/phd", source._fixture_hei, use_llm=True)
    assert isinstance(parsed, list)
    assert len(parsed) == 2
    titles = {s.title for s in parsed}
    assert "LLM Advanced materials title" in titles
    assert "LLM Robotics title" in titles
    # Each section must have a distinct dedupe hint so they do not collide.
    hints = {s.dedupe_hint for s in parsed}
    assert len(hints) == 2
    assert all(s.raw.get("grouped_page") for s in parsed)
