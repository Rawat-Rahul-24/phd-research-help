"""Tests for user-configurable countries and discipline fields."""
from pathlib import Path

import pytest

from phd_search import config
from phd_search.core import classifier, store
from phd_search.core.models import Studentship
from phd_search.seed import hesa_loader
from phd_search.webapp import queries


@pytest.fixture()
def db(tmp_path: Path):
    p = tmp_path / "test.db"
    store.init_db(p)
    conn = store.connect(p)
    store.upsert_disciplines(conn, [("Economics", ["economics"])])
    yield conn
    conn.close()


def test_enabled_countries_reads_config(monkeypatch):
    monkeypatch.setattr(
        config, "settings", config.lru_cache(maxsize=1)(lambda: {"countries": ["Wales", "Scotland"]})
    )
    config.settings.cache_clear()
    assert config.enabled_countries() == ["Wales", "Scotland"]
    config.settings = config._load_settings_orig if hasattr(config, "_load_settings_orig") else config.settings


def test_scraper_enforce_countries_default(monkeypatch):
    monkeypatch.setattr(config, "settings", config.lru_cache(maxsize=1)(lambda: {}))
    config.settings.cache_clear()
    assert config.scraper_enforce_countries() is True


def test_query_studentships_respects_allowed_countries(db):
    for title, country in [("UK Project", "England"), ("Scotland Project", "Scotland")]:
        s = Studentship(
            title=title,
            university_name="UCL" if country == "England" else "Edinburgh",
            country=country,
            project_url=f"https://example.org/{country}",
            source="jobs.ac.uk",
            raw={},
        )
        store.upsert_studentship(db, s)

    result = queries.query_studentships(db, allowed_countries=["Scotland"], limit=10)
    assert len(result["rows"]) == 1
    assert result["rows"][0]["country"] == "Scotland"


def test_hesa_fallback_list_respects_enabled_countries(monkeypatch):
    monkeypatch.setattr(
        config, "settings", config.lru_cache(maxsize=1)(lambda: {"countries": ["Scotland"]})
    )
    config.settings.cache_clear()
    unis = hesa_loader._fallback_list()
    assert all(u.country == "Scotland" for u in unis)
    assert len(unis) > 0


def test_classifier_fields_come_from_config(monkeypatch):
    fields = [("Fictional Studies", ["fictional"])]

    def _fake_disciplines():
        return {"fields": [{"name": n, "keywords": k} for n, k in fields], "min_confidence": 0.25}

    real_classifier_config = classifier.disciplines_config
    fake_config = config.lru_cache(maxsize=1)(_fake_disciplines)
    monkeypatch.setattr(classifier, "disciplines_config", fake_config)
    classifier._compiled.cache_clear()
    assert classifier.discipline_fields() == fields
    # restore
    monkeypatch.setattr(classifier, "disciplines_config", real_classifier_config)
    classifier._compiled.cache_clear()


def test_relax_country_check_removes_old_constraint(db):
    # New schema already has no constraint; function should be idempotent.
    store.relax_country_check(db)
    sql = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='studentships'"
    ).fetchone()["sql"]
    assert "CHECK (country IN" not in sql


def test_auto_refresh_on_stale_default(monkeypatch):
    monkeypatch.setattr(config, "settings", config.lru_cache(maxsize=1)(lambda: {}))
    config.settings.cache_clear()
    assert config.auto_refresh_on_stale() is True


def test_stale_days_threshold_default(monkeypatch):
    monkeypatch.setattr(config, "settings", config.lru_cache(maxsize=1)(lambda: {}))
    config.settings.cache_clear()
    assert config.stale_days_threshold() == 7


def test_stale_days_threshold_reads_config(monkeypatch):
    monkeypatch.setattr(
        config, "settings", config.lru_cache(maxsize=1)(lambda: {"stale_days_threshold": 14})
    )
    config.settings.cache_clear()
    assert config.stale_days_threshold() == 14


def test_relax_country_check_migrates_old_constraint(tmp_path: Path):
    p = tmp_path / "old.db"
    conn = store.connect(p)
    conn.executescript(
        """
        CREATE TABLE studentships (
            id INTEGER PRIMARY KEY,
            dedupe_key TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL,
            title_norm TEXT NOT NULL,
            university_id INTEGER,
            university_name TEXT NOT NULL,
            country TEXT NOT NULL CHECK (country IN ('England','Scotland')),
            project_url TEXT NOT NULL,
            apply_url TEXT,
            funding_status TEXT,
            funding_source TEXT,
            funding_amount TEXT,
            funding_amount_gbp REAL,
            deadline TEXT,
            supervisor_id INTEGER,
            supervisor_name TEXT,
            source TEXT NOT NULL,
            raw_json TEXT,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            deadline_passed_at TEXT,
            notes TEXT
        );
        """
    )
    conn.commit()
    store.relax_country_check(conn)
    sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='studentships'"
    ).fetchone()["sql"]
    assert "CHECK (country IN" not in sql
    conn.close()
