"""Tests for phd_search.core.runner."""
from __future__ import annotations

import pytest

from phd_search.core import runner, store
from phd_search.core.models import Studentship


@pytest.fixture()
def seeded_db(tmp_path, monkeypatch):
    from phd_search import config

    p = tmp_path / "runner.db"
    store.init_db(p)
    original_settings = config.settings

    @config.lru_cache(maxsize=1)
    def _temp_settings():
        return {**original_settings(), "db_path": str(p)}

    config.settings = _temp_settings
    config.settings.cache_clear()

    conn = store.connect(p)
    store.upsert_disciplines(conn, [("Economics", ["economics"])])
    yield conn
    conn.close()
    config.settings = original_settings
    config.settings.cache_clear()


def _make_studentship(
    *, title: str, source: str, deadline: str | None = None, url: str | None = None
) -> Studentship:
    return Studentship(
        title=title,
        university_name="UCL",
        country="England",
        project_url=url or f"https://example.org/{title.lower().replace(' ', '-')}",
        source=source,
        deadline=deadline,
        disciplines=("Economics",),
        raw={},
    )


class _FakeSource:
    """A minimal source that yields a fixed list of studentships (no network)."""

    rate_limit = 0.0

    def __init__(self, client, items):
        self.client = client
        self.fetches = 0
        self._items = items

    async def run(self):
        for item in self._items:
            yield item


def _fake_registry(items_by_source: dict[str, list[Studentship]]):
    """Build a registry-like object that hands out _FakeSource instances."""

    class _Reg:
        def enabled(self):
            return list(items_by_source)

        def get(self, name):
            items = items_by_source.get(name, [])
            return lambda client: _FakeSource(client, items)

    return _Reg()


async def test_scrape_sources_skips_past_deadline(seeded_db):
    """Past-deadline studentships are never ingested; future ones are."""
    items = [
        _make_studentship(title="Past Project", source="jobs.ac.uk", deadline="2000-01-01"),
        _make_studentship(title="Future Project", source="jobs.ac.uk", deadline="2099-01-01"),
    ]
    reg = _fake_registry({"jobs.ac.uk": items})

    await runner.scrape_sources(["jobs.ac.uk"], registry_=reg)

    titles = {
        r["title"] for r in seeded_db.execute("SELECT title FROM studentships").fetchall()
    }
    assert titles == {"Future Project"}


async def test_scrape_sources_expires_only_the_scraped_source(seeded_db):
    """ADR-0005: a single-source scrape must not close another source's rows.

    Seed an open row for jobs.ac.uk and one for aries, both stale. Scrape
    jobs.ac.uk (yielding nothing, so the stale row is not re-seen). The
    jobs.ac.uk row should close; the aries row must stay open.
    """
    store.upsert_studentship(
        seeded_db, _make_studentship(title="Old Jobs", source="jobs.ac.uk"),
        disciplines=[("Economics", 0.9)],
    )
    store.upsert_studentship(
        seeded_db, _make_studentship(title="Old Aries", source="aries"),
        disciplines=[("Economics", 0.9)],
    )
    seeded_db.commit()
    seeded_db.execute("UPDATE studentships SET last_seen = '2000-01-01T00:00:00'")
    seeded_db.commit()

    reg = _fake_registry({"jobs.ac.uk": [], "aries": []})
    await runner.scrape_sources(["jobs.ac.uk"], registry_=reg)

    rows = {
        r["source"]: r["status"]
        for r in seeded_db.execute("SELECT source, status FROM studentships").fetchall()
    }
    assert rows["jobs.ac.uk"] == "closed"
    assert rows["aries"] == "open"


async def test_refresh_expired_count_sums_per_source_closures(seeded_db, monkeypatch):
    """refresh() reports expired = sum of per-source studentships_closed (no global expiry)."""
    # Two sources, each with one stale open row.
    store.upsert_studentship(
        seeded_db, _make_studentship(title="A", source="jobs.ac.uk", deadline="2099-01-01"),
        disciplines=[("Economics", 0.9)],
    )
    store.upsert_studentship(
        seeded_db, _make_studentship(title="B", source="aries", deadline="2099-01-01"),
        disciplines=[("Economics", 0.9)],
    )
    seeded_db.commit()
    seeded_db.execute("UPDATE studentships SET last_seen = '2000-01-01T00:00:00'")
    seeded_db.commit()

    reg = _fake_registry({"jobs.ac.uk": [], "aries": []})
    orig_scrape_sources = runner.scrape_sources
    monkeypatch.setattr(
        runner,
        "scrape_sources",
        lambda sources, *, refresh, registry_=None: orig_scrape_sources(
            sources, refresh=refresh, registry_=reg
        ),
    )

    async def _no_harvest(*a, **kw):
        return 0

    monkeypatch.setattr("phd_search.core.supervisor_enrich.harvest_from_projects", _no_harvest)
    monkeypatch.setattr("phd_search.core.supervisor_enrich.enrich_all", _no_harvest)

    summary = await runner.refresh()
    assert summary["expired"] == 2
    # Both sources' stale rows closed; no global expiry needed.
    statuses = [r["status"] for r in seeded_db.execute("SELECT status FROM studentships").fetchall()]
    assert all(s == "closed" for s in statuses)