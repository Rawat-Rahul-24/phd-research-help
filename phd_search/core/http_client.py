"""Async HTTP client with per-domain rate limiting, disk cache, and robots.txt respect."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx

from ..config import cache_dir, settings, user_agent
from .log import log_error, log_warning
from .robots import can_fetch


class HttpClient:
    """A polite async HTTP client.

    - One httpx.AsyncClient (HTTP/2) with an identifiable User-Agent.
    - Per-domain token-bucket rate limit.
    - Disk cache of raw responses keyed by sha256(url), with a TTL.
    - robots.txt respected per domain (cached).
    """

    def __init__(self, *, refresh: bool = False, default_rate: float | None = None):
        self._client: httpx.AsyncClient | None = None
        self._refresh = refresh
        self._default_rate = default_rate or float(settings().get("default_rate_limit_seconds", 3.0))
        self._last_request: dict[str, float] = {}  # domain -> last request time
        self._locks: dict[str, asyncio.Lock] = {}
        self._lock_guard = asyncio.Lock()
        self._urls_fetched = 0
        self.cache_ttl = float(settings().get("cache_ttl_hours", 24)) * 3600

    async def __aenter__(self) -> HttpClient:
        self._client = httpx.AsyncClient(
            http2=True,
            headers={"User-Agent": user_agent()},
            follow_redirects=True,
            timeout=httpx.Timeout(30.0),
        )
        return self

    async def __aexit__(self, *exc) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    @property
    def urls_fetched(self) -> int:
        return self._urls_fetched

    def _cache_file(self, url: str) -> Path:
        h = hashlib.sha256(url.encode()).hexdigest()
        return Path(cache_dir()) / f"{h}.json"

    def _read_cache(self, url: str) -> dict | None:
        p = self._cache_file(url)
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            log_warning("Failed to read HTTP cache entry", context={"url": url}, exc=e)
            return None
        if (time.time() - data.get("fetched_at_epoch", 0)) > self.cache_ttl:
            return None
        return data

    def _write_cache(self, url: str, status: int, headers: dict, body: str) -> None:
        p = self._cache_file(url)
        p.write_text(
            json.dumps(
                {
                    "url": url,
                    "status": status,
                    "headers": headers,
                    "body": body,
                    "fetched_at_epoch": time.time(),
                }
            ),
            encoding="utf-8",
        )

    async def _domain_lock(self, domain: str) -> asyncio.Lock:
        if domain not in self._locks:
            async with self._lock_guard:
                self._locks.setdefault(domain, asyncio.Lock())
        return self._locks[domain]

    async def _respect_rate(self, domain: str, rate: float) -> None:
        lock = await self._domain_lock(domain)
        async with lock:
            last = self._last_request.get(domain, 0.0)
            wait = rate - (time.monotonic() - last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request[domain] = time.monotonic()

    async def fetch(
        self,
        url: str,
        *,
        rate: float | None = None,
        force: bool = False,
    ) -> httpx.Response:
        """Fetch a URL with caching and rate limiting. Raises httpx errors on network failure."""
        assert self._client is not None, "HttpClient must be used as an async context manager"
        domain = urlparse(url).netloc

        if not force and not self._refresh:
            cached = self._read_cache(url)
            if cached is not None:
                # The cached body is already-decompressed text, so drop encoding/length
                # headers that would otherwise make httpx re-decode it.
                headers = {
                    k: v
                    for k, v in cached["headers"].items()
                    if k.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
                }
                resp = httpx.Response(
                    status_code=cached["status"],
                    headers=headers,
                    content=cached["body"].encode("utf-8"),
                    request=httpx.Request("GET", url),
                )
                return resp

        # robots check (uses cached disk + the same client via a sync fetcher shim)
        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        if not can_fetch(base, parsed.path, fetcher=self._sync_fetch_robots):
            raise PermissionError(f"robots.txt disallows fetching {url}")

        await self._respect_rate(domain, rate if rate is not None else self._default_rate)
        resp = await self._client.get(url)
        self._urls_fetched += 1
        if resp.status_code < 500:
            self._write_cache(url, resp.status_code, dict(resp.headers), resp.text)
        return resp

    def _sync_fetch_robots(self, robots_url: str) -> str | None:
        """Synchronous robots.txt fetch used by robots.py. Best-effort; may run in async ctx."""
        if self._client is None:
            return None
        # httpx sync vs async: use a one-off sync client to avoid nested event loop issues.
        try:
            with httpx.Client(headers={"User-Agent": user_agent()}, timeout=10.0, follow_redirects=True) as c:
                r = c.get(robots_url)
                return r.text if r.status_code == 200 else None
        except Exception as e:
            log_warning("robots.txt fetch failed", context={"robots_url": robots_url}, exc=e)
            return None

    async def fetch_text(self, url: str, **kw) -> tuple[int, str]:
        try:
            resp = await self.fetch(url, **kw)
            return resp.status_code, resp.text
        except Exception as e:
            log_error("fetch_text failed", context={"url": url}, exc=e)
            raise

    async def fetch_bytes(self, url: str, **kw) -> tuple[int, bytes]:
        """Fetch binary (e.g. PDFs). Bypasses the text-based disk cache."""
        assert self._client is not None
        domain = urlparse(url).netloc
        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        if not can_fetch(base, parsed.path, fetcher=self._sync_fetch_robots):
            raise PermissionError(f"robots.txt disallows fetching {url}")
        await self._respect_rate(domain, kw.pop("rate", self._default_rate))
        try:
            resp = await self._client.get(url)
            self._urls_fetched += 1
            return resp.status_code, resp.content
        except Exception as e:
            log_error("fetch_bytes failed", context={"url": url}, exc=e)
            raise


def absolute(base: str, href: str | None) -> str | None:
    if not href:
        return None
    return urljoin(base, href)