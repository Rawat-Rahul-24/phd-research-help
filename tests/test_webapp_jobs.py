"""Tests for webapp background-job endpoints."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from phd_search.core import store
from phd_search.webapp import app

try:
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover
    pytest.skip("fastapi testclient not available", allow_module_level=True)


@pytest.fixture()
def client(tmp_path: Path):
    """Use a temporary DB and patch config.settings."""
    from phd_search import config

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


def _wait_for_done(job_id: str, client: TestClient, timeout: float = 3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        res = client.get(f"/api/jobs/{job_id}")
        data = res.json()
        if data["status"] in ("done", "failed"):
            return data
        time.sleep(0.1)
    raise RuntimeError("job did not complete in time")


def test_job_refresh(client, monkeypatch):
    calls = []

    async def fake_refresh(*, refresh, on_progress=None):
        if on_progress is not None:
            await on_progress("test", "testing")
        calls.append(refresh)
        return {"harvested": 2, "enriched": 1, "expired": 3, "runs": []}

    monkeypatch.setattr("phd_search.webapp.jobs.runner.refresh", fake_refresh)

    res = client.post("/api/jobs/refresh")
    assert res.status_code == 202
    data = res.json()
    assert data["command"] == "refresh"
    job_id = data["job_id"]

    final = _wait_for_done(job_id, client)
    assert final["status"] == "done"
    assert "3 expired" in final["message"]
    assert calls == [True]


def test_job_scrape_heis(client, monkeypatch):
    from phd_search.core.models import SourceRun

    async def fake_scrape_heis(*, refresh):
        return [SourceRun(command="scrape", source="hei-generic", studentships_new=5, studentships_upserted=7, errors=0)]

    monkeypatch.setattr("phd_search.webapp.jobs.runner.scrape_heis", fake_scrape_heis)

    res = client.post("/api/jobs/scrape-heis")
    assert res.status_code == 202
    job_id = res.json()["job_id"]

    final = _wait_for_done(job_id, client)
    assert final["status"] == "done"
    assert "5 new" in final["message"]


def test_job_expire(client, monkeypatch):
    async def fake_expire():
        return 4

    monkeypatch.setattr("phd_search.webapp.jobs.runner.expire", fake_expire)

    res = client.post("/api/jobs/expire")
    assert res.status_code == 202
    job_id = res.json()["job_id"]

    final = _wait_for_done(job_id, client)
    assert final["status"] == "done"
    assert "4" in final["message"]


def test_job_status_404(client):
    res = client.get("/api/jobs/not-a-job")
    assert res.status_code == 404


def test_tools_page_renders(client):
    res = client.get("/tools")
    assert res.status_code == 200
    assert "Fresh complete search" in res.text


def test_heis_pages_render(client):
    res = client.get("/heis")
    assert res.status_code == 200
    res2 = client.get("/heis/add")
    assert res2.status_code == 200
    assert "Add a university" in res2.text


def test_api_sources_returns_enabled_sources(client):
    res = client.get("/api/sources")
    assert res.status_code == 200
    data = res.json()
    assert isinstance(data["sources"], list)
    assert "hei-generic" in data["sources"]


def test_job_scrape_sources(client, monkeypatch):
    from phd_search.core.models import SourceRun

    async def fake_scrape_sources(sources, *, refresh):
        assert sources == ["ukri"]
        assert refresh is False
        return [SourceRun(command="scrape", source="ukri", studentships_new=3, studentships_upserted=5, errors=0)]

    monkeypatch.setattr("phd_search.webapp.jobs.runner.scrape_sources", fake_scrape_sources)

    res = client.post("/api/jobs/scrape-sources", json={"sources": ["ukri"]})
    assert res.status_code == 202
    job_id = res.json()["job_id"]

    final = _wait_for_done(job_id, client)
    assert final["status"] == "done"
    assert "ukri" in final["message"]
    assert "3 new" in final["message"]


def test_job_scrape_sources_rejects_unknown_source(client):
    res = client.post("/api/jobs/scrape-sources", json={"sources": ["not-a-source"]})
    assert res.status_code == 400
    assert "not-a-source" in res.json()["error"]


def test_auto_refresh_settings_get(client):
    res = client.get("/api/settings/auto-refresh")
    assert res.status_code == 200
    data = res.json()
    assert "enabled" in data
    assert "days" in data


def test_auto_refresh_settings_post(client, monkeypatch):
    saved = {}

    def fake_save_settings(data):
        saved["data"] = data.copy()

    monkeypatch.setattr("phd_search.webapp.app.save_settings", fake_save_settings)

    res = client.post("/api/settings/auto-refresh", json={"enabled": False, "days": 14})
    assert res.status_code == 200
    data = res.json()
    assert data["enabled"] is False
    assert data["days"] == 14
    assert saved["data"]["auto_refresh_on_stale"] is False
    assert saved["data"]["stale_days_threshold"] == 14


def test_auto_refresh_settings_post_rejects_invalid_days(client):
    res = client.post("/api/settings/auto-refresh", json={"enabled": True, "days": 0})
    assert res.status_code == 400
    res2 = client.post("/api/settings/auto-refresh", json={"enabled": True, "days": 366})
    assert res2.status_code == 400


def test_api_jobs_list_returns_recent_jobs(client, monkeypatch):
    from phd_search.webapp import jobs

    jobs.JOBS.clear()

    job1 = jobs.create_job("refresh")
    job1.status = "done"
    job1.message = "Refresh complete"
    job1.finished_at = "2026-07-12T12:00:00"

    job2 = jobs.create_job("expire")
    job2.status = "running"

    res = client.get("/api/jobs")
    assert res.status_code == 200
    data = res.json()
    commands = {j["command"] for j in data}
    assert "refresh" in commands
    assert "expire" in commands
    statuses = {j["command"]: j["status"] for j in data}
    assert statuses.get("refresh") == "done"
    assert statuses.get("expire") == "running"
