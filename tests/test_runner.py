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
    s = Studentship(
        title="Old Project",
        university_name="UCL",
        country="England",
        project_url="https://example.org/old",
        source="jobs.ac.uk",
        raw={},
    )
    store.upsert_studentship(conn, s, disciplines=[("Economics", 0.9)])
    conn.commit()
    yield conn
    conn.close()
    config.settings = original_settings
    config.settings.cache_clear()


async def test_expire_marks_unseen_as_closed(seeded_db):
    """expire() should flip open rows whose last_seen predates the run to closed."""
    # Force last_seen to be in the past.
    seeded_db.execute("UPDATE studentships SET last_seen = '2000-01-01T00:00:00'")
    seeded_db.commit()

    changed = await runner.expire()
    assert changed == 1
    row = seeded_db.execute("SELECT status FROM studentships WHERE title='Old Project'").fetchone()
    assert row["status"] == "closed"


async def test_expire_with_no_unseen_rows(seeded_db):
    """expire() returns 0 when every open row was seen this cycle."""
    changed = await runner.expire()
    assert changed == 0
