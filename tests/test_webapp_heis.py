"""Tests for the HEI management web UI."""
from __future__ import annotations

from pathlib import Path

import pytest

from phd_search import config
from phd_search.core import store
from phd_search.webapp import app

try:
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover
    pytest.skip("fastapi testclient not available", allow_module_level=True)


@pytest.fixture()
def client(tmp_path: Path, monkeypatch):
    """Use a temporary DB and a temporary sources.yaml."""
    db = tmp_path / "api.db"
    store.init_db(db)
    original_settings = config.settings

    @config.lru_cache(maxsize=1)
    def _temp_settings():
        return {**original_settings(), "db_path": str(db)}

    config.settings = _temp_settings
    config.settings.cache_clear()

    # Point config at a temporary config dir.
    from phd_search.config import save_sources_config

    monkeypatch.setattr("phd_search.config.CONFIG_DIR", tmp_path)

    # Seed the temp sources.yaml with a minimal skeleton.
    seed = {
        "sources": {
            "hei-generic": {
                "enabled": True,
                "rate_limit_seconds": 3.0,
                "heis": [
                    {"name": "University of Manchester", "country": "England", "listing_url": "https://example.org/manchester"}
                ],
            }
        }
    }
    save_sources_config(seed)
    config.sources_config.cache_clear()

    with TestClient(app.app) as c:
        yield c, tmp_path, seed

    config.settings = original_settings
    config.settings.cache_clear()


def test_heis_page_lists_configured_heis(client):
    c, _, _ = client
    res = c.get("/heis")
    assert res.status_code == 200
    assert "University of Manchester" in res.text


def test_add_hei_endpoint_writes_yaml(client):
    c, tmp_path, _ = client
    res = c.post(
        "/api/heis",
        data={
            "name": "University of Bristol",
            "country": "England",
            "listing_url": "https://example.org/bristol/phd",
            "funding_source": "Bristol scholarship",
            "href_hints": "/phd/\n/project/",
            "use_llm": "true",
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["hei"]["name"] == "University of Bristol"
    assert data["hei"]["href_hints"] == ["/phd/", "/project/"]

    # Verify the YAML was actually written.
    import yaml

    cfg = yaml.safe_load((tmp_path / "sources.yaml").read_text())
    heis = cfg["sources"]["hei-generic"]["heis"]
    names = [h["name"] for h in heis]
    assert "University of Bristol" in names
    assert "University of Manchester" in names


def test_add_hei_rejects_missing_name(client):
    c, _, _ = client
    res = c.post("/api/heis", data={"country": "England", "listing_url": "https://example.org/x"})
    # FastAPI returns 422 when a required Form field is missing.
    assert res.status_code == 422


def test_add_hei_rejects_invalid_country(client):
    c, _, _ = client
    res = c.post(
        "/api/heis",
        data={"name": "Foo", "country": "Wales", "listing_url": "https://example.org/x"},
    )
    assert res.status_code == 400


def test_delete_hei_removes_from_yaml(client):
    c, tmp_path, _ = client
    res = c.delete("/api/heis/University%20of%20Manchester")
    assert res.status_code == 200
    data = res.json()
    assert data["deleted"] == "University of Manchester"
    assert data["remaining"] == 0

    import yaml

    cfg = yaml.safe_load((tmp_path / "sources.yaml").read_text())
    heis = cfg["sources"]["hei-generic"]["heis"]
    assert "University of Manchester" not in [h["name"] for h in heis]


def test_delete_hei_returns_404_for_unknown(client):
    c, _, _ = client
    res = c.delete("/api/heis/Unknown%20University")
    assert res.status_code == 404
