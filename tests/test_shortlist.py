"""Tests for the shortlist feature (DB helpers + web API)."""
from pathlib import Path

import pytest

from phd_search.core import store
from phd_search.core.models import Studentship
from phd_search.webapp import queries
from phd_search.webapp.app import app

try:
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover
    pytest.skip("fastapi testclient not available", allow_module_level=True)


@pytest.fixture()
def db(tmp_path: Path):
    p = tmp_path / "test.db"
    store.init_db(p)
    conn = store.connect(p)
    store.upsert_disciplines(conn, [("Economics", ["economics"])])
    s = Studentship(
        title="Migration and the City",
        university_name="University of Edinburgh",
        country="Scotland",
        project_url="https://example.org/x",
        source="jobs.ac.uk",
        supervisor_name="Prof Smith",
        raw={},
    )
    store.upsert_studentship(conn, s, disciplines=[("Economics", 0.9)])
    s2 = Studentship(
        title="Green Hydrogen Transitions",
        university_name="UCL",
        country="England",
        project_url="https://example.org/y",
        source="jobs.ac.uk",
        supervisor_name="Prof Jones",
        raw={},
    )
    store.upsert_studentship(conn, s2, disciplines=[("Economics", 0.8)])
    yield conn
    conn.close()


@pytest.fixture()
def client(tmp_path: Path):
    """Use a temporary DB for API tests by patching config.settings."""
    from phd_search import config

    p = tmp_path / "api.db"
    store.init_db(p)
    original_settings = config.settings

    @config.lru_cache(maxsize=1)
    def _temp_settings():
        return {**original_settings(), "db_path": str(p)}

    config.settings = _temp_settings
    config.settings.cache_clear()
    # Ensure the temp DB has the shortlist table for databases created before this feature.
    conn = store.connect(p)
    store.ensure_shortlist_table(conn)
    # Seed one row.
    store.upsert_disciplines(conn, [("Economics", ["economics"])])
    s = Studentship(
        title="Test Project",
        university_name="UCL",
        country="England",
        project_url="https://example.org/z",
        source="jobs.ac.uk",
        raw={},
    )
    _, sid = store.upsert_studentship(conn, s, disciplines=[("Economics", 0.9)])
    conn.commit()
    conn.close()
    with TestClient(app) as c:
        yield c, sid
    config.settings = original_settings
    config.settings.cache_clear()


def test_set_and_get_shortlist(db):
    sid = db.execute("SELECT id FROM studentships").fetchone()["id"]
    assert store.get_shortlist(db, sid) is None
    row = store.set_shortlist(db, sid, starred=True, comment="Looks promising")
    assert row["starred"] == 1
    assert row["comment"] == "Looks promising"
    fetched = store.get_shortlist(db, sid)
    assert fetched["starred"] == 1
    assert fetched["comment"] == "Looks promising"


def test_set_shortlist_updates_only_provided_fields(db):
    sid = db.execute("SELECT id FROM studentships LIMIT 1").fetchone()["id"]
    store.set_shortlist(db, sid, starred=True, comment="initial")
    store.set_shortlist(db, sid, comment="updated")
    row = store.get_shortlist(db, sid)
    assert row["starred"] == 1
    assert row["comment"] == "updated"


def test_list_shortlisted_only_returns_starred(db):
    ids = [r["id"] for r in db.execute("SELECT id FROM studentships").fetchall()]
    store.set_shortlist(db, ids[0], starred=True, comment="keep")
    store.set_shortlist(db, ids[1], starred=False, comment="skip")
    rows = store.list_shortlisted(db)
    assert len(rows) == 1
    assert rows[0]["id"] == ids[0]
    assert rows[0]["comment"] == "keep"


def test_query_studentships_includes_shortlist_columns(db):
    sid = db.execute("SELECT id FROM studentships LIMIT 1").fetchone()["id"]
    store.set_shortlist(db, sid, starred=True, comment="q")
    result = queries.query_studentships(db, limit=10)
    starred = next(r for r in result["rows"] if r["id"] == sid)
    assert starred["starred"] == 1
    assert starred["comment"] == "q"


def test_get_studentship_includes_shortlist_columns(db):
    sid = db.execute("SELECT id FROM studentships LIMIT 1").fetchone()["id"]
    store.set_shortlist(db, sid, starred=True, comment="detail")
    row = queries.get_studentship(db, sid)
    assert row["starred"] == 1
    assert row["comment"] == "detail"


def test_api_shortlist_toggle_and_comment(client):
    c, sid = client
    res = c.post(f"/api/studentship/{sid}/shortlist", json={"starred": True})
    assert res.status_code == 200
    assert res.json()["starred"] == 1

    res = c.post(f"/api/studentship/{sid}/shortlist", json={"comment": "API note"})
    assert res.status_code == 200
    data = res.json()
    assert data["starred"] == 1
    assert data["comment"] == "API note"


def test_shortlist_page_renders(client):
    c, sid = client
    c.post(f"/api/studentship/{sid}/shortlist", json={"starred": True, "comment": "page note"})
    res = c.get("/shortlist")
    assert res.status_code == 200
    assert "Test Project" in res.text
    assert "page note" in res.text
