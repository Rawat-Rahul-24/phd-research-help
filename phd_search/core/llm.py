"""Async LLM client abstraction supporting Ollama, OpenAI, Anthropic, and Gemini.

Providers are imported lazily so missing optional dependencies do not break unrelated
commands. Configuration lives under ``config/settings.yaml`` in the ``llm:`` block.
"""
from __future__ import annotations

import abc
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

from ..config import cache_dir, settings
from .log import log_error


class LLMClient(abc.ABC):
    """Async LLM completion client."""

    def __init__(self, model: str, temperature: float = 0.1, timeout: float | None = None):
        self.model = model
        self.temperature = temperature
        self.timeout = timeout

    @abc.abstractmethod
    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> str:
        """Return the model's raw text response for the given messages."""
        ...


class CachedLLMClient(LLMClient):
    """Disk-caching wrapper around another LLM client."""

    def __init__(
        self,
        inner: LLMClient,
        *,
        ttl_hours: float = 168.0,
        cache_root: Path | None = None,
    ):
        super().__init__(inner.model, inner.temperature, inner.timeout)
        self.inner = inner
        self.ttl_seconds = ttl_hours * 3600
        self.cache_root = cache_root or (Path(cache_dir()) / "llm")
        self.cache_root.mkdir(parents=True, exist_ok=True)

    def _cache_path(self, key: str) -> Path:
        return self.cache_root / f"{key}.json"

    def _cache_key(self, messages: list[dict[str, str]], json_schema: dict[str, Any] | None) -> str:
        payload = {
            "provider": self.inner.__class__.__name__,
            "model": self.model,
            "temperature": self.temperature,
            "messages": messages,
            "json_schema": json_schema,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def _read_cache(self, key: str) -> str | None:
        path = self._cache_path(key)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if (time.time() - data.get("cached_at_epoch", 0)) > self.ttl_seconds:
            return None
        return data.get("response")

    def _write_cache(self, key: str, response: str) -> None:
        path = self._cache_path(key)
        path.write_text(
            json.dumps(
                {
                    "response": response,
                    "cached_at_epoch": time.time(),
                    "model": self.model,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> str:
        key = self._cache_key(messages, json_schema)
        cached = self._read_cache(key)
        if cached is not None:
            return cached
        response = await self.inner.complete(messages, json_schema=json_schema, temperature=temperature)
        self._write_cache(key, response)
        return response


class OllamaLLM(LLMClient):
    """Ollama (local or Ollama Cloud) client.

    Uses the ``ollama`` Python SDK exactly like the documented sync example, just via
    ``AsyncClient`` so it fits the async scraper.

        from ollama import chat
        response = chat(model='gemma4', messages=[{'role': 'user', 'content': 'Hello!'}])
        print(response.message.content)

    For Ollama Cloud, set ``host="https://ollama.com"`` and pass an
    ``Authorization: Bearer`` header via the ``OLLAMA_API_KEY`` env var.
    """

    def __init__(
        self,
        model: str,
        *,
        host: str | None = None,
        api_key: str | None = None,
        temperature: float = 0.1,
        timeout: float | None = None,
    ):
        super().__init__(model, temperature, timeout)
        import ollama

        headers = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        kwargs: dict[str, Any] = {"headers": headers}
        if host is not None:
            kwargs["host"] = host
        if timeout is not None:
            kwargs["timeout"] = timeout
        self._client = ollama.AsyncClient(**kwargs)

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> str:
        try:
            response = await self._client.chat(
                model=self.model,
                messages=messages,
                format="json" if json_schema is not None else None,
                options={"temperature": temperature if temperature is not None else self.temperature},
            )
            return response.message.content or ""
        except Exception as e:
            log_error(
                "Ollama completion failed",
                context={"model": self.model, "host": getattr(self._client, "_host", None)},
                exc=e,
            )
            raise


class OpenAILLM(LLMClient):
    """OpenAI-compatible client (also works with any OpenAI-compatible endpoint)."""

    def __init__(
        self,
        model: str,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        temperature: float = 0.1,
        timeout: float | None = None,
    ):
        super().__init__(model, temperature, timeout)
        import openai

        kwargs: dict[str, Any] = {"api_key": api_key}
        if base_url is not None:
            kwargs["base_url"] = base_url
        if timeout is not None:
            kwargs["timeout"] = timeout
        self._client = openai.AsyncOpenAI(**kwargs)

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> str:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature if temperature is not None else self.temperature,
        }
        if json_schema is not None:
            kwargs["response_format"] = {"type": "json_object"}
        try:
            response = await self._client.chat.completions.create(**kwargs)
            return response.choices[0].message.content or ""
        except Exception as e:
            log_error(
                "OpenAI completion failed",
                context={"model": self.model},
                exc=e,
            )
            raise


class AnthropicLLM(LLMClient):
    """Anthropic Messages API client."""

    def __init__(
        self,
        model: str,
        *,
        api_key: str | None = None,
        temperature: float = 0.1,
        timeout: float | None = None,
    ):
        super().__init__(model, temperature, timeout)
        import anthropic

        kwargs: dict[str, Any] = {"api_key": api_key}
        if timeout is not None:
            kwargs["timeout"] = timeout
        self._client = anthropic.AsyncAnthropic(**kwargs)

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
    ) -> str:
        system: str | None = None
        api_messages: list[dict[str, str]] = []
        for m in messages:
            if m.get("role") == "system":
                system = m.get("content")
            else:
                api_messages.append({"role": m.get("role", "user"), "content": m.get("content", "")})

        # Ask for JSON explicitly since Anthropic has no native json_object flag.
        if json_schema is not None and system:
            system = f"{system}\nReturn only a JSON object matching the schema. Do not wrap in markdown."

        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": api_messages,
            "max_tokens": 4096,
            "temperature": temperature if temperature is not None else self.temperature,
        }
        if system:
            kwargs["system"] = system
        try:
            response = await self._client.messages.create(**kwargs)
            return response.content[0].text
        except Exception as e:
            log_error(
                "Anthropic completion failed",
                context={"model": self.model},
                exc=e,
            )
            raise


class GeminiLLM(LLMClient):
    """Google Gemini client via the ``google-genai`` SDK."""

    def __init__(
        self,
        model: str,
        *,
        api_key: str | None = None,
        temperature: float = 0.1,
        timeout: float | None = None,
    ):
        super().__init__(model, temperature, timeout)
        from google import genai

        kwargs: dict[str, Any] = {"api_key": api_key}
        self._client = genai.Client(**kwargs)
        self._timeout = timeout

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
        timeout: float | None = None,
    ) -> str:
        from google.genai import types

        system: str | None = None
        user_parts: list[str] = []
        for m in messages:
            if m.get("role") == "system":
                system = m.get("content")
            elif m.get("role") == "user":
                user_parts.append(m.get("content", ""))

        contents = "\n\n".join(user_parts)
        config_kwargs: dict[str, Any] = {
            "response_mime_type": "application/json" if json_schema is not None else "text/plain",
            "temperature": temperature if temperature is not None else self.temperature,
        }
        if system:
            config_kwargs["system_instruction"] = system
        if self._timeout is not None:
            config_kwargs["timeout"] = self._timeout

        try:
            response = await self._client.aio.models.generate_content(
                model=self.model,
                contents=contents,
                config=types.GenerateContentConfig(**config_kwargs),
            )
            return response.text or ""
        except Exception as e:
            log_error(
                "Gemini completion failed",
                context={"model": self.model},
                exc=e,
            )
            raise


def _api_key(cfg: dict[str, Any]) -> str | None:
    env_name = cfg.get("api_key_env")
    if env_name:
        return os.environ.get(env_name)
    return cfg.get("api_key") or os.environ.get("OPENAI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("GOOGLE_API_KEY")


def llm_client() -> LLMClient | None:
    """Build an LLM client from ``config/settings.yaml`` if ``llm.enabled`` is true.

    Returns ``None`` when LLM is disabled or no provider is configured.
    """
    cfg = settings().get("llm") or {}
    if not cfg.get("enabled", False):
        return None

    provider = (cfg.get("provider") or "ollama").lower()
    model = cfg.get("model")
    if not model:
        log_error("LLM disabled: no model configured", context={"provider": provider})
        return None

    temperature = float(cfg.get("temperature", 0.1))
    timeout = cfg.get("timeout_seconds")
    timeout = float(timeout) if timeout is not None else None
    key = _api_key(cfg)

    try:
        if provider == "ollama":
            inner: LLMClient = OllamaLLM(
                model,
                host=cfg.get("host"),
                api_key=key,
                temperature=temperature,
                timeout=timeout,
            )
        elif provider == "openai":
            inner = OpenAILLM(
                model,
                api_key=key,
                base_url=cfg.get("host"),
                temperature=temperature,
                timeout=timeout,
            )
        elif provider == "anthropic":
            inner = AnthropicLLM(model, api_key=key, temperature=temperature, timeout=timeout)
        elif provider == "gemini":
            inner = GeminiLLM(model, api_key=key, temperature=temperature, timeout=timeout)
        else:
            log_error("LLM disabled: unknown provider", context={"provider": provider})
            return None
    except Exception as e:
        log_error("LLM client initialisation failed", context={"provider": provider, "model": model}, exc=e)
        return None

    if cfg.get("cache", True):
        return CachedLLMClient(inner, ttl_hours=float(cfg.get("cache_ttl_hours", 168)))
    return inner
