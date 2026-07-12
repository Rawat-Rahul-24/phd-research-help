"""Re-runnable background runner shared by the CLI and web UI.

This module exposes the same scrape/refresh/expire logic as the CLI commands without
printing to the console, so FastAPI routes can call it inside background jobs.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from .. import config as cfg
from . import classifier, store
from .http_client import HttpClient
from .log import log_error, log_warning
from .models import SourceRun, Supervisor


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


async def scrape_sources(
    sources: list[str] | None,
    *,
    refresh: bool = False,
    registry_: Any = None,
) -> list[SourceRun]:
    """Run one or more source scrapers and upsert results.

    Returns one SourceRun per source executed (including failed runs).
    """
    from ..sources import registry as default_registry

    reg = registry_ or default_registry
    enabled = [s for s in reg.enabled() if (sources is None or s in sources)]
    runs: list[SourceRun] = []
    if not enabled:
        return runs

    allowed_countries = set(cfg.enabled_countries())
    enforce_countries_global = cfg.scraper_enforce_countries()

    for sname in enabled:
        src_cls = reg.get(sname)
        run = SourceRun(command="scrape", source=sname)
        conn = store.connect()
        try:
            async with HttpClient(refresh=refresh) as client:
                src = src_cls(client)
                src.rate_limit = float(
                    cfg.sources_config().get("sources", {}).get(sname, {}).get(
                        "rate_limit_seconds", src.rate_limit
                    )
                )
                # Sources can opt out of country enforcement (e.g. UK-wide grant calls).
                enforce_countries = enforce_countries_global and getattr(src, "enforce_countries", True)
                n_new = n_upserted = n_skipped = 0
                errors: list[dict[str, str]] = []
                async for s in src.run():
                    try:
                        if enforce_countries and s.country not in allowed_countries:
                            n_skipped += 1
                            continue
                        uid = store.resolve_university_id(conn, s.university_name)
                        sid_ = None
                        if s.supervisor_name:
                            sid_ = store.upsert_supervisor(
                                conn,
                                Supervisor(
                                    name=s.supervisor_name,
                                    email=s.supervisor_email,
                                    profile_url=s.supervisor_profile_url,
                                    expertise=s.supervisor_expertise,
                                    university_name=s.university_name,
                                    source_url=s.project_url,
                                ),
                                university_id=uid,
                            )
                        discs = [
                            (n, c)
                            for n, c in classifier.classify(
                                s.title + " " + str(s.raw.get("description", "")),
                                prior_fields=list(s.disciplines),
                            )
                        ]
                        is_new, _ = store.upsert_studentship(
                            conn, s, university_id=uid, supervisor_id=sid_, disciplines=discs
                        )
                        n_upserted += 1
                        n_new += int(is_new)
                        if n_upserted % 20 == 0:
                            conn.commit()
                    except Exception as e:  # pragma: no cover
                        err = {"url": s.project_url, "msg": str(e)}
                        errors.append(err)
                        log_error(
                            f"Upsert failed for {s.source}",
                            context={
                                "source": sname,
                                "url": s.project_url,
                                "university": s.university_name,
                                "title": s.title,
                                "error": err,
                            },
                            exc=e,
                        )
                if n_skipped > 0:
                    log_warning(
                        f"Skipped {n_skipped} studentships outside enabled countries",
                        context={"source": sname},
                    )
                conn.commit()
            run.finished_at = run.started_at  # placeholder; enriched below
            # Browser-backed sources don't use the httpx client; prefer its counter.
            run.urls_fetched = client.urls_fetched or getattr(src, "fetches", 0)
            run.studentships_upserted = n_upserted
            run.studentships_new = n_new
            run.errors = len(errors)
            run.error_log = errors[:200]
            store.log_run(conn, run)
        except Exception as e:
            log_error(
                f"Source run failed: {sname}",
                context={"source": sname},
                exc=e,
            )
            run.errors = 1
            run.error_log = [{"url": "", "msg": str(e)}]
            store.log_run(conn, run)
        finally:
            conn.close()
        runs.append(run)
    return runs


async def scrape_heis(*, refresh: bool = False) -> list[SourceRun]:
    """Run only the hei-generic source."""
    return await scrape_sources(["hei-generic"], refresh=refresh)


async def refresh(
    *,
    refresh: bool = False,
    on_progress: Any | None = None,
) -> dict[str, Any]:
    """Full re-run: scrape all enabled sources, harvest + enrich supervisors, then expire.

    Returns a summary dict suitable for the UI job status endpoint.
    ``on_progress`` is an optional async callable receiving (phase, detail) updates.
    """
    from ..core.supervisor_enrich import enrich_all, harvest_from_projects

    async def _emit(phase: str, detail: str = "") -> None:
        if on_progress is not None:
            await on_progress(phase, detail)

    try:
        await _emit("scraping", "Running enabled source scrapers")
        runs = await scrape_sources(None, refresh=refresh)
        await _emit("harvesting", "Mining supervisor emails from project pages")
        harvested = await harvest_from_projects(refresh=refresh)
        await _emit("enriching", "Filling supervisor expertise from profile pages")
        enriched = await enrich_all(refresh=refresh)
        await _emit("expiring", "Marking stale studentships closed/expired")
        changed = await expire()
        return {
            "runs": [run.to_row() for run in runs],
            "harvested": harvested,
            "enriched": enriched,
            "expired": changed,
        }
    except Exception as e:
        log_error("Refresh run failed", context={"refresh": refresh}, exc=e)
        raise


async def expire() -> int:
    """Mark studentships not seen this run as closed/expired. Returns count changed."""
    today = date.today().isoformat()
    conn = store.connect()
    try:
        changed = store.expire_unseen(conn, datetime.now().isoformat(timespec="seconds"), today)
    finally:
        conn.close()
    return changed
