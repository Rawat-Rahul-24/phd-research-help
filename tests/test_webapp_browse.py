"""Tests for browse and detail page rendering."""
from __future__ import annotations

from pathlib import Path

import pytest

from phd_search import config
from phd_search.core import store
from phd_search.core.models import Studentship
from phd_search.webapp import app

try:
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover
    pytest.skip("fastapi testclient not available", allow_module_level=True)


@pytest.fixture()
def client(tmp_path: Path):
    """Use a temporary DB and patch config.settings."""
    p = tmp_path / "api.db"
    store.init_db(p)
    original_settings = config.settings

    @config.lru_cache(maxsize=1)
    def _temp_settings():
        return {**original_settings(), "db_path": str(p)}

    config.settings = _temp_settings
    config.settings.cache_clear()
    with TestClient(app.app) as c:
        yield c
    config.settings = original_settings
    config.settings.cache_clear()


def _seed_studentship(conn):
    s = Studentship(
        title="Test PhD in Economics",
        university_name="University of Test",
        country="England",
        project_url="https://example.org/advert/very-long-url-path",
        apply_url="https://example.org/apply/very-long-url-path",
        source="jobs.ac.uk",
        supervisor_name="Dr. A. Tester",
        supervisor_email="a.tester@example.org",
        funding_status="Funded",
        deadline="2026-12-01",
    )
    store.upsert_studentship(conn, s)
    conn.commit()
    return conn.execute("SELECT id FROM studentships LIMIT 1").fetchone()["id"]


def test_browse_shows_comment_in_notes_column(client):
    db = Path(config.settings()["db_path"])
    conn = store.connect(db)
    sid = _seed_studentship(conn)
    store.set_shortlist(conn, sid, comment="Looks promising - follow up")
    conn.close()

    res = client.get("/")
    assert res.status_code == 200
    assert "Looks promising - follow up" in res.text


def test_browse_has_no_actions_column(client):
    db = Path(config.settings()["db_path"])
    conn = store.connect(db)
    _seed_studentship(conn)
    conn.close()

    res = client.get("/")
    assert res.status_code == 200
    assert "Test PhD in Economics" in res.text
    # Title is clickable; there should be no separate Actions column / View link.
    assert "<th scope=\"col\">Actions</th>" not in res.text
    assert ">View</a>" not in res.text


def test_detail_page_uses_go_redirects(client):
    db = Path(config.settings()["db_path"])
    conn = store.connect(db)
    sid = _seed_studentship(conn)
    conn.close()

    res = client.get(f"/studentship/{sid}")
    assert res.status_code == 200
    # Real external URLs should not appear anywhere in the rendered HTML.
    assert "https://example.org/advert/very-long-url-path" not in res.text
    assert "https://example.org/apply/very-long-url-path" not in res.text
    # Buttons use the /go/ redirect endpoints instead.
    assert f'href="/go/{sid}/project"' in res.text
    assert f'href="/go/{sid}/apply"' in res.text
    assert "View original advert" in res.text
    assert "Apply" in res.text


def test_go_redirects_to_project_and_apply_urls(client):
    db = Path(config.settings()["db_path"])
    conn = store.connect(db)
    sid = _seed_studentship(conn)
    conn.close()

    res = client.get(f"/go/{sid}/project", follow_redirects=False)
    assert res.status_code == 307
    assert res.headers["location"] == "https://example.org/advert/very-long-url-path"

    res = client.get(f"/go/{sid}/apply", follow_redirects=False)
    assert res.status_code == 307
    assert res.headers["location"] == "https://example.org/apply/very-long-url-path"
