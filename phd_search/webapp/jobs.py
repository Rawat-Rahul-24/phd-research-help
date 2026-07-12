"""In-memory background job tracker for long-running scrapes from the web UI.

Jobs survive as long as the server process is running. This is intentional for the
single-user local app: after restart the user simply triggers a new run.
"""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..config import clear_caches
from ..core import runner
from ..core.log import log_error


@dataclass
class Job:
    id: str
    command: str
    status: str = "pending"  # pending | running | done | failed
    message: str = ""
    progress: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)
    started_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    finished_at: str | None = None


JOBS: dict[str, Job] = {}


def create_job(command: str) -> Job:
    job = Job(id=str(uuid.uuid4())[:8], command=command)
    JOBS[job.id] = job
    return job


def get_job(job_id: str) -> Job | None:
    return JOBS.get(job_id)


def list_jobs(limit: int = 10) -> list[Job]:
    """Return recent jobs sorted by start time (newest first)."""
    return sorted(JOBS.values(), key=lambda j: j.started_at, reverse=True)[:limit]


async def _run_with_caches_cleared(coro):
    """Clear config caches before any background run so on-disk YAML changes are picked up."""
    clear_caches()
    return await coro


async def run_refresh(job: Job, *, refresh: bool = True) -> None:
    job.status = "running"

    async def _on_progress(phase: str, detail: str) -> None:
        job.progress = {"phase": phase, "detail": detail}

    try:
        result = await _run_with_caches_cleared(runner.refresh(refresh=refresh, on_progress=_on_progress))
        job.status = "done"
        job.message = (
            f"Refresh complete: {result['expired']} expired, "
            f"{result['harvested']} harvested, {result['enriched']} enriched."
        )
        job.progress = {"phase": "done", "detail": "Refresh finished"}
        job.result = result
    except Exception as e:  # noqa: BLE001
        job.status = "failed"
        job.message = f"Refresh failed: {e}"
        job.progress = {"phase": "failed", "detail": str(e)}
        log_error("Background refresh job failed", context={"job_id": job.id, "command": job.command}, exc=e)
    finally:
        job.finished_at = datetime.now().isoformat(timespec="seconds")


async def run_scrape_heis(job: Job, *, refresh: bool = False) -> None:
    job.status = "running"
    job.progress = {"phase": "running", "detail": "Scraping HEIs"}
    try:
        runs = await _run_with_caches_cleared(runner.scrape_heis(refresh=refresh))
        total_new = sum(r.studentships_new for r in runs)
        total_upserted = sum(r.studentships_upserted for r in runs)
        errors = sum(r.errors for r in runs)
        job.status = "done"
        job.message = f"HEIs scraped: {total_new} new, {total_upserted} upserted, {errors} errors."
        job.progress = {"phase": "done", "detail": f"{total_new} new, {total_upserted} upserted"}
        job.result = {"runs": [r.to_row() for r in runs], "total_new": total_new, "total_upserted": total_upserted, "errors": errors}
    except Exception as e:  # noqa: BLE001
        job.status = "failed"
        job.message = f"HEI scrape failed: {e}"
        job.progress = {"phase": "failed", "detail": str(e)}
        log_error("Background HEI scrape job failed", context={"job_id": job.id, "command": job.command}, exc=e)
    finally:
        job.finished_at = datetime.now().isoformat(timespec="seconds")


async def run_scrape_sources(job: Job, sources: list[str], *, refresh: bool = False) -> None:
    job.status = "running"
    job.progress = {"phase": "running", "detail": f"Scraping {', '.join(sources)}"}
    try:
        runs = await _run_with_caches_cleared(runner.scrape_sources(sources, refresh=refresh))
        total_new = sum(r.studentships_new for r in runs)
        total_upserted = sum(r.studentships_upserted for r in runs)
        errors = sum(r.errors for r in runs)
        job.status = "done"
        names = ", ".join(sources)
        job.message = f"Scraped {names}: {total_new} new, {total_upserted} upserted, {errors} errors."
        job.progress = {"phase": "done", "detail": f"{total_new} new, {total_upserted} upserted"}
        job.result = {"runs": [r.to_row() for r in runs], "total_new": total_new, "total_upserted": total_upserted, "errors": errors}
    except Exception as e:  # noqa: BLE001
        job.status = "failed"
        job.message = f"Source scrape failed: {e}"
        job.progress = {"phase": "failed", "detail": str(e)}
        log_error("Background source scrape job failed", context={"job_id": job.id, "command": job.command, "sources": sources}, exc=e)
    finally:
        job.finished_at = datetime.now().isoformat(timespec="seconds")


async def run_expire(job: Job) -> None:
    job.status = "running"
    job.progress = {"phase": "running", "detail": "Expiring stale rows"}
    try:
        changed = await _run_with_caches_cleared(runner.expire())
        job.status = "done"
        job.message = f"Marked {changed} rows closed/expired."
        job.progress = {"phase": "done", "detail": f"{changed} rows expired"}
        job.result = {"expired": changed}
    except Exception as e:  # noqa: BLE001
        job.status = "failed"
        job.message = f"Expire failed: {e}"
        job.progress = {"phase": "failed", "detail": str(e)}
        log_error("Background expire job failed", context={"job_id": job.id, "command": job.command}, exc=e)
    finally:
        job.finished_at = datetime.now().isoformat(timespec="seconds")


def start_job(command: str, *, refresh: bool | None = None, sources: list[str] | None = None) -> Job:
    job = create_job(command)
    if command == "refresh":
        coro = run_refresh(job, refresh=refresh if refresh is not None else True)
    elif command == "scrape-heis":
        coro = run_scrape_heis(job, refresh=refresh if refresh is not None else False)
    elif command == "scrape-sources":
        if not sources:
            raise ValueError("scrape-sources requires a non-empty sources list")
        coro = run_scrape_sources(job, sources, refresh=refresh if refresh is not None else False)
    elif command == "expire":
        coro = run_expire(job)
    else:
        raise ValueError(f"Unknown job command: {command}")
    # Fire-and-forget; the route returns 202 immediately.
    asyncio.create_task(coro)
    return job
