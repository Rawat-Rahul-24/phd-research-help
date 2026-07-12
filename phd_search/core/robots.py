"""robots.txt fetching, caching, and permission checks."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

from ..config import cache_dir, settings, user_agent

_ROBOTS_CACHE: dict[str, tuple[RobotFileParser, float]] = {}


def _robots_url(base_url: str) -> str:
    p = urlparse(base_url)
    return f"{p.scheme}://{p.netloc}/robots.txt"


def _cache_path(robots_url: str) -> Path:
    h = hashlib.sha256(robots_url.encode()).hexdigest()
    return Path(cache_dir()) / f"robots_{h}.txt"


def get_parser(base_url: str, fetcher=None) -> RobotFileParser | None:
    """Return a RobotFileParser for the domain of base_url, cached for robots_ttl_hours.
    `fetcher` is an optional callable(url) -> str returning the robots.txt body.
    Returns None if robots.txt cannot be fetched (default to allow-but-slow)."""
    ttl = float(settings().get("robots_ttl_hours", 168)) * 3600
    key = urlparse(base_url).netloc
    now = time.time()
    cached = _ROBOTS_CACHE.get(key)
    if cached and (now - cached[1]) < ttl:
        return cached[0]

    robots_url = _robots_url(base_url)
    body = None
    cpath = _cache_path(robots_url)
    if cpath.exists():
        try:
            body = cpath.read_text(encoding="utf-8")
        except OSError:
            body = None
    if body is None and fetcher is not None:
        try:
            body = fetcher(robots_url)
        except Exception:
            body = None
    if body is None and cpath.exists():
        # fall back to stale disk copy
        try:
            body = cpath.read_text(encoding="utf-8")
        except OSError:
            body = None

    parser = RobotFileParser()
    if body:
        try:
            parser.parse(body.splitlines())
            cpath.write_text(body, encoding="utf-8")
        except Exception:
            parser = None
    else:
        parser = None  # no robots -> allow-but-slow (handled by caller)

    if parser is not None:
        _ROBOTS_CACHE[key] = (parser, now)
    return parser


def can_fetch(base_url: str, path: str, fetcher=None) -> bool:
    """True if robots.txt allows fetching `path` (or no robots.txt available)."""
    parser = get_parser(base_url, fetcher)
    if parser is None:
        return True
    full = path if path.startswith("/") else "/" + path
    return parser.can_fetch(user_agent(), full)