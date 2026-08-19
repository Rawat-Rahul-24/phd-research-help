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
from .models import FundingInfo, SourceRun, Studentship, Supervisor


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
                n_new = n_upserted = n_funding_upserted = n_skipped = n_past_deadline = 0
                errors: list[dict[str, str]] = []
                skip_past = cfg.skip_past_deadline()
                async for item in src.run():
                    try:
                        if isinstance(item, FundingInfo):
                            f: FundingInfo = item
                            if enforce_countries and f.country not in allowed_countries:
                                n_skipped += 1
                                continue
                            store.upsert_funding_info(conn, f)
                            n_funding_upserted += 1
                            if n_funding_upserted % 20 == 0:
                                conn.commit()
                            continue

                        s: Studentship = item
                        if enforce_countries and s.country not in allowed_countries:
                            n_skipped += 1
                            continue
                        # Universal gate: never ingest opportunities whose
                        # application deadline has already passed. hei-generic
                        # also filters this per-HEI before yielding, but sources
                        # like jobs.ac.uk / ukri / uni-direct do not, so without
                        # this they store lapsed adverts as 'open' until a later
                        # expire run flips them.
                        if skip_past and _is_past_deadline(s.deadline):
                            n_past_deadline += 1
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
                        # Prefer the source's own discipline decisions (which already do
                        # title-first classification and only fall back to a short body
                        # snippet). Long technical descriptions dilute keyword density and
                        # push otherwise-clear discipline matches below the confidence
                        # threshold, so only re-classify in the runner when the source did
                        # not produce any discipline tags.
                        source_disciplines = list(s.disciplines)
                        if source_disciplines:
                            discs = [(n, 1.0) for n in source_disciplines]
                        else:
                            snippet = (s.title + " " + str(s.raw.get("description", ""))[:500]).strip()
                            discs = [
                                (n, c)
                                for n, c in classifier.classify(snippet)
                            ]
                        is_new, _ = store.upsert_studentship(
                            conn, s, university_id=uid, supervisor_id=sid_, disciplines=discs
                        )
                        n_upserted += 1
                        n_new += int(is_new)
                        if n_upserted % 20 == 0:
                            conn.commit()
                    except Exception as e:  # pragma: no cover
                        err = {"url": getattr(item, "project_url", getattr(item, "page_url", "")), "msg": str(e)}
                        errors.append(err)
                        log_error(
                            f"Upsert failed for {getattr(item, 'source', sname)}",
                            context={
                                "source": sname,
                                "url": getattr(item, "project_url", getattr(item, "page_url", "")),
                                "university": getattr(item, "university_name", ""),
                                "title": getattr(item, "title", ""),
                                "error": err,
                            },
                            exc=e,
                        )
                if n_skipped > 0:
                    log_warning(
                        f"Skipped {n_skipped} rows outside enabled countries",
                        context={"source": sname},
                    )
                if n_past_deadline > 0:
                    log_warning(
                        f"Skipped {n_past_deadline} rows with a past deadline",
                        context={"source": sname},
                    )
                # Rebuild potential studentship->funding links from the latest data.
                if n_funding_upserted > 0 or n_upserted > 0:
                    store.recompute_funding_links(conn)
                conn.commit()
            run.finished_at = run.started_at  # placeholder; enriched below
            # Browser-backed sources don't use the httpx client; prefer its counter.
            run.urls_fetched = client.urls_fetched or getattr(src, "fetches", 0)
            run.studentships_upserted = n_upserted
            run.studentships_new = n_new
            run.errors = len(errors)
            run.error_log = errors[:200]
            # Close stale rows for this source only, so a single-source scrape does
            # not accidentally expire data belonging to other sources (ADR-0005).
            # Done before log_run so the closed count is recorded on the run.
            today = date.today().isoformat()
            run.studentships_closed = store.expire_unseen(
                conn, run.started_at, today, source=sname
            )
            store.expire_unseen_funding_info(conn, run.started_at, source=sname)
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
    """Full re-run: scrape all enabled sources, harvest + enrich supervisors.

    Expiry is per-source and happens inside ``scrape_sources`` as each source
    finishes (ADR-0005: a global expiry on a partial run is a data-loss bug, so
    refresh must not run one). The ``expired`` summary is the sum of per-source
    closures.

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
        expired = sum(r.studentships_closed for r in runs)
        await _emit("harvesting", "Mining supervisor emails from project pages")
        harvested = await harvest_from_projects(refresh=refresh)
        await _emit("enriching", "Filling supervisor expertise from profile pages")
        enriched = await enrich_all(refresh=refresh)
        return {
            "runs": [run.to_row() for run in runs],
            "harvested": harvested,
            "enriched": enriched,
            "expired": expired,
        }
    except Exception as e:
        log_error("Refresh run failed", context={"refresh": refresh}, exc=e)
        raise


def _is_past_deadline(deadline: str | None) -> bool:
    """True if ``deadline`` is a valid ISO date that has already passed.

    Unparseable / missing deadlines are treated as not-past so that we never
    drop a row merely because we failed to parse its date.
    """
    if not deadline:
        return False
    try:
        return date.fromisoformat(deadline) < date.today()
    except ValueError:
        return False
