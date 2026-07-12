"""Tests for the LLM client abstraction and caching layer."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from phd_search.core.llm import CachedLLMClient, LLMClient


class FakeLLM(LLMClient):
    """Deterministic in-memory fake for testing caching and extraction."""

    def __init__(self, responses: list[str] | None = None):
        super().__init__("fake-model", temperature=0.1)
        self.responses = responses or ['{"answer": 42}']
        self.calls: list[list[dict[str, str]]] = []
        self.index = 0

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> str:
        self.calls.append(messages)
        response = self.responses[self.index % len(self.responses)]
        self.index += 1
        return response


@pytest.fixture()
def cache_root(tmp_path: Path) -> Path:
    return tmp_path / "llm_cache"


async def test_cached_llm_returns_inner_response(cache_root: Path):
    fake = FakeLLM(['{"title": "Test"}'])
    cached = CachedLLMClient(fake, cache_root=cache_root, ttl_hours=1.0)
    messages = [{"role": "user", "content": "hello"}]
    result = await cached.complete(messages, json_schema={"title": "string"})
    assert result == '{"title": "Test"}'
    assert len(fake.calls) == 1


async def test_cached_llm_uses_disk_cache(cache_root: Path):
    fake = FakeLLM(['{"title": "First"}'])
    cached = CachedLLMClient(fake, cache_root=cache_root, ttl_hours=1.0)
    messages = [{"role": "user", "content": "hello"}]

    first = await cached.complete(messages, json_schema={"title": "string"})
    second = await cached.complete(messages, json_schema={"title": "string"})

    assert first == second
    assert len(fake.calls) == 1  # second hit the cache
    # Cache file was written.
    assert any(cache_root.iterdir())


async def test_cached_llm_respects_ttl(cache_root: Path):
    fake = FakeLLM(['{"title": "First"}', '{"title": "Second"}'])
    cached = CachedLLMClient(fake, cache_root=cache_root, ttl_hours=-1.0)
    messages = [{"role": "user", "content": "hello"}]

    first = await cached.complete(messages, json_schema={"title": "string"})
    second = await cached.complete(messages, json_schema={"title": "string"})

    assert first != second
    assert len(fake.calls) == 2


async def test_cached_llm_json_schema_keyed(cache_root: Path):
    fake = FakeLLM(['{"a": 1}', '{"b": 2}'])
    cached = CachedLLMClient(fake, cache_root=cache_root, ttl_hours=1.0)
    messages = [{"role": "user", "content": "hello"}]

    a = await cached.complete(messages, json_schema={"a": "int"})
    b = await cached.complete(messages, json_schema={"b": "int"})

    assert json.loads(a) == {"a": 1}
    assert json.loads(b) == {"b": 2}
    assert len(fake.calls) == 2
