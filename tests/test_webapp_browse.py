"""Tests for browse and detail page rendering."""
from __future__ import annotations

from pathlib import Path

import pytest

from phd_search import config
from phd_search.core import store
from phd_search.core.models import FundingInfo, Studentship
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


def _seed_funding_and_link(conn):
    s = Studentship(
        title="Econ PhD at Test University",
        university_name="University of Test",
        country="England",
        project_url="https://example.org/econ",
        source="hei-generic",
        disciplines=("Economics",),
        raw={},
    )
    _, sid = store.upsert_studentship(conn, s, disciplines=[("Economics", 0.9)])
    f = FundingInfo(
        title="Test Scholarship",
        university_name="University of Test",
        country="England",
        page_url="https://example.org/funding/test",
        source="hei-generic",
        is_phd_relevant=True,
        eligible_disciplines=["Economics"],
        raw={},
    )
    _, fid = store.upsert_funding_info(conn, f)
    store.link_studentship_funding(conn, sid, fid, "discipline_match")
    conn.commit()
    return sid, fid


def test_funding_list_page_renders(client):
    db = Path(config.settings()["db_path"])
    conn = store.connect(db)
    _seed_funding_and_link(conn)
    conn.close()

    res = client.get("/funding")
    assert res.status_code == 200
    assert "Test Scholarship" in res.text
    assert "University of Test" in res.text
    assert "1 potential match" in res.text


def test_funding_detail_page_renders(client):
    db = Path(config.settings()["db_path"])
    conn = store.connect(db)
    sid, fid = _seed_funding_and_link(conn)
    conn.close()

    res = client.get(f"/funding/{fid}")
    assert res.status_code == 200
    assert "Test Scholarship" in res.text
    assert "Econ PhD at Test University" in res.text
    assert "potential" in res.text


def test_api_funding_returns_linked_studentships(client):
    db = Path(config.settings()["db_path"])
    conn = store.connect(db)
    sid, fid = _seed_funding_and_link(conn)
    conn.close()

    res = client.get(f"/api/funding/{fid}")
    assert res.status_code == 200
    data = res.json()
    assert data["title"] == "Test Scholarship"
    assert len(data["linked_studentships"]) == 1
    assert data["linked_studentships"][0]["id"] == sid


def test_studentship_detail_shows_related_funding(client):
    db = Path(config.settings()["db_path"])
    conn = store.connect(db)
    sid, fid = _seed_funding_and_link(conn)
    conn.close()

    res = client.get(f"/studentship/{sid}")
    assert res.status_code == 200
    assert "Potential funding" in res.text
    assert "Test Scholarship" in res.text


def test_browse_has_university_filter(client):
    db = Path(config.settings()["db_path"])
    conn = store.connect(db)
    _seed_studentship(conn)
    conn.close()

    res = client.get("/")
    assert res.status_code == 200
    assert 'name="university"' in res.text
    assert "All HEIs" in res.text
    # The HEI filter is a searchable combobox, not a bare <select>.
    assert 'data-combo' in res.text
    assert "University of Test" in res.text  # appears as a combobox option


def test_browse_pagination_shows_page_links(client):
    db = Path(config.settings()["db_path"])
    conn = store.connect(db)
    for i in range(55):
        s = Studentship(
            title=f"Project {i}",
            university_name="University of Test",
            country="England",
            project_url=f"https://example.org/{i}",
            source="jobs.ac.uk",
            raw={},
        )
        store.upsert_studentship(conn, s)
    conn.commit()
    conn.close()

    res = client.get("/")
    assert res.status_code == 200
    assert "of 55 results" in res.text
    assert 'class="pagination"' in res.text
    assert 'page=2' in res.text


def test_browse_university_filter_hides_other_unis(client):
    db = Path(config.settings()["db_path"])
    conn = store.connect(db)
    s1 = Studentship(
        title="UCL Project",
        university_name="UCL",
        country="England",
        project_url="https://example.org/ucl",
        source="jobs.ac.uk",
        raw={},
    )
    s2 = Studentship(
        title="Edinburgh Project",
        university_name="University of Edinburgh",
        country="Scotland",
        project_url="https://example.org/ed",
        source="jobs.ac.uk",
        raw={},
    )
    store.upsert_studentship(conn, s1)
    store.upsert_studentship(conn, s2)
    conn.commit()
    conn.close()

    res = client.get("/?university=UCL")
    assert res.status_code == 200
    assert "UCL Project" in res.text
    assert "Edinburgh Project" not in res.text


def test_api_studentships_returns_pagination_metadata(client):
    db = Path(config.settings()["db_path"])
    conn = store.connect(db)
    for i in range(5):
        s = Studentship(
            title=f"Project {i}",
            university_name="University of Test",
            country="England",
            project_url=f"https://example.org/{i}",
            source="jobs.ac.uk",
            raw={},
        )
        store.upsert_studentship(conn, s)
    conn.commit()
    conn.close()

    res = client.get("/api/studentships?per_page=2&page=1")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 5
    assert len(data["rows"]) == 2
    assert data["limit"] == 2
    assert data["offset"] == 0
