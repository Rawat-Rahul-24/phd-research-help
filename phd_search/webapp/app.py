"""FastAPI application serving a local-only searchable UI."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from .. import config as cfg
from ..config import (
    auto_refresh_on_stale,
    enabled_countries,
    save_settings,
    save_sources_config,
    sources_config,
    stale_days_threshold,
)
from ..core import classifier, store
from ..core.log import log_error
from ..sources import registry as sources_registry
from . import jobs, queries

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    conn = store.connect()
    try:
        store.ensure_shortlist_table(conn)
        store.ensure_funding_tables(conn)
        store.relax_country_check(conn)
    finally:
        conn.close()
    yield


class ShortlistUpdate(BaseModel):
    starred: bool | None = None
    comment: str | None = None


class ScrapeSourcesRequest(BaseModel):
    sources: list[str]
    refresh: bool = False


class AutoRefreshSettings(BaseModel):
    enabled: bool
    days: int


app = FastAPI(title="phd-search-help", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


_PAGE_SIZE = 50


@app.get("/", response_class=HTMLResponse)
async def index(
    request: Request,
    search: str | None = None,
    country: str | None = None,
    university: str | None = None,
    discipline: str | None = None,
    source: str | None = None,
    deadline_from: str | None = None,
    deadline_to: str | None = None,
    funding_only: bool = False,
    page: int = 1,
):
    if page < 1:
        page = 1
    conn = store.connect()
    try:
        result = queries.query_studentships(
            conn,
            search=search or None,
            country=country or None,
            university=university or None,
            discipline=discipline or None,
            source=source or None,
            deadline_from=deadline_from or None,
            deadline_to=deadline_to or None,
            funding_only=funding_only,
            limit=_PAGE_SIZE,
            offset=(page - 1) * _PAGE_SIZE,
        )
        disciplines = queries.list_disciplines(conn)
        sources = [r["source"] for r in conn.execute(
            "SELECT DISTINCT source FROM studentships ORDER BY source").fetchall()]
        universities = [r["university_name"] for r in conn.execute(
            """SELECT DISTINCT university_name FROM studentships
               WHERE status='open' ORDER BY university_name""").fetchall()]
        s = store.stats(conn)
    finally:
        conn.close()

    total_pages = (result["total"] + _PAGE_SIZE - 1) // _PAGE_SIZE if result["total"] else 1
    return TEMPLATES.TemplateResponse(
        request,
        "index.html",
        {
            "rows": result["rows"],
            "disciplines": disciplines,
            "sources": sources,
            "universities": universities,
            "countries": enabled_countries(),
            "stats": s,
            "filters": {
                "search": search or "",
                "country": country or "",
                "university": university or "",
                "discipline": discipline or "",
                "source": source or "",
                "deadline_from": deadline_from or "",
                "deadline_to": deadline_to or "",
                "funding_only": funding_only,
            },
            "pagination": {
                "page": page,
                "per_page": _PAGE_SIZE,
                "total": result["total"],
                "total_pages": total_pages,
                "has_prev": page > 1,
                "has_next": page < total_pages,
            },
        },
    )


@app.get("/api/studentships", response_class=JSONResponse)
async def api_studentships(
    search: str | None = None,
    country: str | None = None,
    university: str | None = None,
    discipline: str | None = None,
    source: str | None = None,
    deadline_from: str | None = None,
    deadline_to: str | None = None,
    funding_only: bool = False,
    page: int = 1,
    per_page: int = 50,
):
    if page < 1:
        page = 1
    if per_page < 1 or per_page > 500:
        per_page = 50
    conn = store.connect()
    try:
        result = queries.query_studentships(
            conn, search=search or None, country=country or None, university=university or None,
            discipline=discipline or None, source=source or None,
            deadline_from=deadline_from or None, deadline_to=deadline_to or None,
            funding_only=funding_only, limit=per_page, offset=(page - 1) * per_page,
        )
    finally:
        conn.close()
    return result


@app.get("/studentship/{sid}", response_class=HTMLResponse)
async def detail(request: Request, sid: int):
    conn = store.connect()
    try:
        row = queries.get_studentship(conn, sid)
        if not row:
            return HTMLResponse("Not found", status_code=404)
        row["related_funding"] = store.get_funding_for_studentship(conn, sid)
    finally:
        conn.close()
    return TEMPLATES.TemplateResponse(request, "detail.html", {"row": row})


@app.get("/funding", response_class=HTMLResponse)
async def funding_list(request: Request):
    conn = store.connect()
    try:
        rows = store.list_funding_info(conn)
    finally:
        conn.close()
    return TEMPLATES.TemplateResponse(request, "funding.html", {"rows": rows})


@app.get("/funding/{fid}", response_class=HTMLResponse)
async def funding_detail(request: Request, fid: int):
    conn = store.connect()
    try:
        row = store.get_funding_info(conn, fid)
        if not row:
            return HTMLResponse("Not found", status_code=404)
        row["linked_studentships"] = store.get_studentships_for_funding(conn, fid)
    finally:
        conn.close()
    return TEMPLATES.TemplateResponse(request, "funding_detail.html", {"row": row})


@app.get("/api/funding", response_class=JSONResponse)
async def api_funding():
    conn = store.connect()
    try:
        rows = store.list_funding_info(conn)
    finally:
        conn.close()
    return rows


@app.get("/api/funding/{fid}", response_class=JSONResponse)
async def api_funding_detail(fid: int):
    conn = store.connect()
    try:
        row = store.get_funding_info(conn, fid)
        if not row:
            return JSONResponse({"error": "Not found"}, status_code=404)
        row["linked_studentships"] = store.get_studentships_for_funding(conn, fid)
    finally:
        conn.close()
    return row


@app.get("/go/{sid}/{kind}")
async def go(request: Request, sid: int, kind: str):
    """Redirect to the external project or apply URL without exposing it in page HTML."""
    if kind not in {"project", "apply"}:
        return HTMLResponse("Not found", status_code=404)
    conn = store.connect()
    try:
        row = queries.get_studentship(conn, sid)
        if not row:
            return HTMLResponse("Not found", status_code=404)
        url = row.get("project_url") if kind == "project" else row.get("apply_url")
        if not url:
            return HTMLResponse("Not found", status_code=404)
    finally:
        conn.close()
    return RedirectResponse(url=url)


@app.post("/api/studentship/{sid}/shortlist", response_class=JSONResponse)
async def update_shortlist(sid: int, update: ShortlistUpdate):
    conn = store.connect()
    try:
        row = store.set_shortlist(
            conn,
            sid,
            starred=update.starred,
            comment=update.comment,
        )
    finally:
        conn.close()
    return row


@app.get("/shortlist", response_class=HTMLResponse)
async def shortlist(request: Request):
    conn = store.connect()
    try:
        rows = store.list_shortlisted(conn)
    finally:
        conn.close()
    return TEMPLATES.TemplateResponse(request, "shortlist.html", {"rows": rows})


@app.get("/tools", response_class=HTMLResponse)
async def tools(request: Request):
    conn = store.connect()
    try:
        s = store.stats(conn)
        last_run = conn.execute(
            "SELECT * FROM run_log ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    return TEMPLATES.TemplateResponse(
        request,
        "tools.html",
        {
            "stats": s,
            "last_run": dict(last_run) if last_run else None,
            "sources": sources_registry.enabled(),
            "auto_refresh_enabled": auto_refresh_on_stale(),
            "auto_refresh_days": stale_days_threshold(),
            "jobs": [job.__dict__ for job in jobs.list_jobs()],
        },
    )


@app.post("/api/jobs/refresh", response_class=JSONResponse, status_code=202)
async def api_job_refresh():
    job = jobs.start_job("refresh", refresh=True)
    return {"job_id": job.id, "command": job.command, "status": job.status}


@app.post("/api/jobs/scrape-heis", response_class=JSONResponse, status_code=202)
async def api_job_scrape_heis():
    job = jobs.start_job("scrape-heis", refresh=False)
    return {"job_id": job.id, "command": job.command, "status": job.status}


@app.get("/api/sources", response_class=JSONResponse)
async def api_sources():
    """Return the list of currently enabled source names."""
    return {"sources": sources_registry.enabled()}


@app.post("/api/jobs/scrape-sources", response_class=JSONResponse, status_code=202)
async def api_job_scrape_sources(body: ScrapeSourcesRequest):
    """Start a background scrape for the selected sources only."""
    enabled = set(sources_registry.enabled())
    unknown = [s for s in body.sources if s not in enabled]
    if unknown:
        return JSONResponse(
            {"error": f"Unknown or disabled sources: {', '.join(unknown)}"},
            status_code=400,
        )
    if not body.sources:
        return JSONResponse({"error": "No sources selected"}, status_code=400)
    job = jobs.start_job("scrape-sources", sources=body.sources, refresh=body.refresh)
    return {"job_id": job.id, "command": job.command, "status": job.status}


@app.get("/api/settings/auto-refresh", response_class=JSONResponse)
async def api_auto_refresh_settings():
    return {"enabled": auto_refresh_on_stale(), "days": stale_days_threshold()}


@app.post("/api/settings/auto-refresh", response_class=JSONResponse)
async def api_update_auto_refresh_settings(body: AutoRefreshSettings):
    if not 1 <= body.days <= 365:
        return JSONResponse({"error": "days must be between 1 and 365"}, status_code=400)
    settings = cfg.settings()
    settings["auto_refresh_on_stale"] = body.enabled
    settings["stale_days_threshold"] = body.days
    save_settings(settings)
    return {"enabled": body.enabled, "days": body.days}


@app.get("/api/jobs/{job_id}", response_class=JSONResponse)
async def api_job_status(job_id: str):
    job = jobs.get_job(job_id)
    if not job:
        return JSONResponse({"error": "Job not found"}, status_code=404)
    return {
        "id": job.id,
        "command": job.command,
        "status": job.status,
        "message": job.message,
        "progress": job.progress,
        "result": job.result,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
    }


@app.get("/api/jobs", response_class=JSONResponse)
async def api_jobs_list():
    """Return recent background scrape jobs."""
    return [
        {
            "id": job.id,
            "command": job.command,
            "status": job.status,
            "message": job.message,
            "progress": job.progress,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
        }
        for job in jobs.list_jobs()
    ]


@app.delete("/api/heis/{name:path}", response_class=JSONResponse)
async def api_hei_delete(name: str):
    """Remove a HEI by name from config/sources.yaml."""
    cfg = sources_config()
    heis = cfg.get("sources", {}).get("hei-generic", {}).get("heis", [])
    original_len = len(heis)
    heis[:] = [h for h in heis if h.get("name") != name]
    if len(heis) == original_len:
        log_error("HEI delete failed: not found", context={"name": name})
        return JSONResponse({"error": "HEI not found"}, status_code=404)
    save_sources_config(cfg)
    return {"deleted": name, "remaining": len(heis)}


@app.get("/heis", response_class=HTMLResponse)
async def heis_list(request: Request):
    cfg = sources_config()
    heis = list(cfg.get("sources", {}).get("hei-generic", {}).get("heis", []))
    return TEMPLATES.TemplateResponse(request, "heis.html", {"heis": heis})


@app.get("/heis/add", response_class=HTMLResponse)
async def hei_add_form(request: Request):
    return TEMPLATES.TemplateResponse(
        request, "add_hei.html", {"countries": enabled_countries()}
    )


@app.post("/api/heis", response_class=JSONResponse)
async def api_hei_add(
    name: str = Form(...),
    country: str = Form(...),
    listing_url: str = Form(...),
    funding_source: str = Form(""),
    href_hints: str = Form(""),
    use_llm: bool = Form(False),
):
    name = name.strip()
    if not name:
        return JSONResponse({"error": "Name is required"}, status_code=400)
    if not listing_url.strip():
        return JSONResponse({"error": "Listing URL is required"}, status_code=400)
    if country not in enabled_countries():
        return JSONResponse({"error": "Invalid country"}, status_code=400)

    hints = [h.strip() for h in href_hints.replace(",", "\n").split("\n") if h.strip()]
    new_hei: dict[str, object] = {
        "name": name,
        "country": country,
        "listing_url": listing_url.strip(),
    }
    if funding_source.strip():
        new_hei["funding_source"] = funding_source.strip()
    if hints:
        new_hei["href_hints"] = hints
    if use_llm:
        new_hei["use_llm"] = True

    cfg = sources_config()
    sources = cfg.setdefault("sources", {})
    hei_generic = sources.setdefault("hei-generic", {})
    hei_generic.setdefault("enabled", True)
    hei_generic.setdefault("rate_limit_seconds", 3.0)
    hei_generic.setdefault("max_detail_pages_per_hei", 50)
    heis = hei_generic.setdefault("heis", [])
    heis.append(new_hei)
    save_sources_config(cfg)
    return {"hei": new_hei}


@app.get("/api/config", response_class=JSONResponse)
async def api_config():
    return {
        "countries": enabled_countries(),
        "disciplines": [name for name, _ in classifier.discipline_fields()],
    }