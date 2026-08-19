"""Configuration loading. Reads YAML files from the config/ directory."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

# The package sits at <repo>/phd_search; config is at <repo>/config.
REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = REPO_ROOT / "config"


def _load(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _save(path: Path, data: dict[str, Any]) -> None:
    """Write data back to a YAML config file. Comments/formatting are not preserved."""
    with path.open("w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, sort_keys=False, default_flow_style=False, allow_unicode=True)


@lru_cache(maxsize=1)
def settings() -> dict[str, Any]:
    return _load(CONFIG_DIR / "settings.yaml")


@lru_cache(maxsize=1)
def sources_config() -> dict[str, Any]:
    return _load(CONFIG_DIR / "sources.yaml")


@lru_cache(maxsize=1)
def disciplines_config() -> dict[str, Any]:
    return _load(CONFIG_DIR / "disciplines.yaml")


@lru_cache(maxsize=1)
def universities_seed() -> dict[str, Any]:
    return _load(CONFIG_DIR / "universities_seed.yaml")


@lru_cache(maxsize=1)
def mission_groups() -> dict[str, Any]:
    return _load(CONFIG_DIR / "mission_groups.yaml")


def data_dir() -> Path:
    d = REPO_ROOT / settings().get("data_dir", "data")
    d.mkdir(parents=True, exist_ok=True)
    return d


def cache_dir() -> Path:
    cdir = Path(settings().get("cache_dir", "data/cache"))
    if not cdir.is_absolute():
        cdir = data_dir() / "cache"
    cdir.mkdir(parents=True, exist_ok=True)
    return cdir


def db_path() -> Path:
    p = Path(settings().get("db_path", "data/phd.db"))
    if not p.is_absolute():
        p = data_dir() / p.name
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def user_agent() -> str:
    return settings().get(
        "user_agent", "phd-search-help/0.1 (personal research)"
    )


def enabled_countries() -> list[str]:
    """Return the configured list of countries to include."""
    return list(settings().get("countries", ["England", "Scotland", "Northern Ireland"]))


def scraper_enforce_countries() -> bool:
    """Whether the scraper should drop rows whose country is not in enabled_countries."""
    return bool(settings().get("scraper_enforce_countries", True))


def skip_past_deadline() -> bool:
    """Whether the runner should drop studentships whose deadline has already passed."""
    return bool(settings().get("skip_past_deadline", True))


def auto_refresh_on_stale() -> bool:
    """Whether run.sh should auto-refresh when the newest open studentship is stale."""
    return bool(settings().get("auto_refresh_on_stale", True))


def stale_days_threshold() -> int:
    """Number of days after which run.sh considers studentship data stale."""
    return int(settings().get("stale_days_threshold", 7))


def raw_country_map() -> dict[str, str | None]:
    """Map raw country/region codes from registers to canonical country names."""
    return dict(settings().get("raw_country_codes", {}))


def clear_caches() -> None:
    """Clear cached configs (useful when config files change during a session)."""
    settings.cache_clear()
    sources_config.cache_clear()
    disciplines_config.cache_clear()
    universities_seed.cache_clear()
    mission_groups.cache_clear()


def save_sources_config(data: dict[str, Any]) -> None:
    """Write the full sources config back to config/sources.yaml and clear the cache."""
    _save(CONFIG_DIR / "sources.yaml", data)
    sources_config.cache_clear()


def save_settings(data: dict[str, Any]) -> None:
    """Write the full settings config back to config/settings.yaml and clear the cache."""
    _save(CONFIG_DIR / "settings.yaml", data)
    settings.cache_clear()