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
        "deadline": "2026-05-01",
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
    <p>Application deadline: 31st March 2026</p>
    <p>This project will investigate the economics of climate adaptation.</p>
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
    assert s.deadline == "2026-05-01"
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
    assert s.deadline == "2026-03-31"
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
