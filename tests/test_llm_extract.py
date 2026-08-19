"""Tests for structured LLM extraction helpers."""
from __future__ import annotations

import json
from typing import Any

import pytest

from phd_search.core.llm import LLMClient
from phd_search.core.llm_extract import (
    extract_project_links,
    extract_studentship,
    extract_supervisor_profile,
)


class FakeLLM(LLMClient):
    def __init__(self, response: str):
        super().__init__("fake")
        self.response = response
        self.last_messages: list[dict[str, str]] | None = None

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> str:
        self.last_messages = messages
        return self.response


@pytest.fixture()
def llm():
    return FakeLLM


async def test_extract_studentship_parses_json():
    response = json.dumps(
        {
            "title": "Climate adaptation PhD",
            "description": "Looks at climate adaptation economics.",
            "deadline": "2026-03-31",
            "funding_status": "Funded",
            "funding_amount": "£18000",
            "funding_source": "ESRC",
            "supervisor_name": "Dr Anna Smith",
            "supervisor_email": "anna.smith@example.ac.uk",
            "apply_url": "https://uni.ac.uk/apply/1",
            "disciplines": ["Economics", "Geography"],
        }
    )
    result = await extract_studentship(FakeLLM(response), "some page text", "https://uni.ac.uk/p/1", "Uni X")
    assert result["title"] == "Climate adaptation PhD"
    assert result["deadline"] == "2026-03-31"
    assert result["disciplines"] == ["Economics", "Geography"]
    assert result.get("_llm_error") is None


async def test_extract_studentship_strips_markdown_fence():
    response = '```json\n{"title": "Fenced"}\n```'
    result = await extract_studentship(FakeLLM(response), "text", "url", "Uni")
    assert result["title"] == "Fenced"


async def test_extract_studentship_handles_invalid_json():
    result = await extract_studentship(FakeLLM("not json"), "text", "url", "Uni")
    assert result.get("_llm_error") is not None


async def test_extract_studentship_defaults_missing_keys():
    response = '{"title": "Only title"}'
    result = await extract_studentship(FakeLLM(response), "text", "url", "Uni")
    assert result["title"] == "Only title"
    assert result.get("deadline") is None
    assert result.get("_llm_error") is None


async def test_extract_supervisor_profile_rejects_low_confidence():
    response = json.dumps(
        {"name": "Dr X", "email": "x@y.ac.uk", "expertise": "Stuff", "profile_confidence": "low"}
    )
    result = await extract_supervisor_profile(FakeLLM(response), "text", "url", "Dr X")
    assert result["profile_confidence"] == "low"


async def test_extract_project_links_returns_list():
    response = json.dumps(
        {
            "links": [
                {"title": "Project A", "url": "/phd/a"},
                {"title": "Project B", "url": "https://uni.ac.uk/phd/b"},
            ]
        }
    )
    links = await extract_project_links(FakeLLM(response), "listing text", "https://uni.ac.uk/list")
    assert len(links) == 2
    assert links[0] == {"title": "Project A", "url": "/phd/a"}


async def test_classify_page_and_links_returns_typed_links():
    from phd_search.core.llm_extract import classify_page_and_links

    response = json.dumps(
        {
            "page_type": "listing",
            "reason": "Index of PhD projects",
            "links": [
                {"url": "/phd/a", "type": "opportunity"},
                {"url": "/funding", "type": "funding_info"},
            ],
        }
    )
    result = await classify_page_and_links(
        FakeLLM(response), "listing text", "https://uni.ac.uk/list", [
            {"title": "Project A", "url": "/phd/a"},
            {"title": "Funding", "url": "/funding"},
        ]
    )
    assert result["page_type"] == "listing"
    assert result["links"][0]["type"] == "opportunity"
    assert result["links"][1]["type"] == "funding_info"


async def test_extract_funding_info_parses_phd_relevance():
    from phd_search.core.llm_extract import extract_funding_info

    response = json.dumps(
        {
            "title": "ESRC Doctoral Studentship",
            "funding_body": "ESRC",
            "description": "Full studentship for doctoral research in social sciences.",
            "is_phd_relevant": True,
            "eligible_countries": ["Home", "Overseas"],
            "eligible_disciplines": ["Economics", "Migration Studies"],
            "eligibility_conditions": ["First-class honours"],
            "application_deadline": "2026-01-31",
            "application_url": "https://uni.ac.uk/apply",
            "funding_amount": "£18000",
            "duration": "3 years",
        }
    )
    result = await extract_funding_info(FakeLLM(response), "page text", "https://uni.ac.uk/funding", "Uni X")
    assert result["title"] == "ESRC Doctoral Studentship"
    assert result["is_phd_relevant"] is True
    assert result["eligible_disciplines"] == ["Economics", "Migration Studies"]
    assert result.get("_llm_error") is None
