"""CLI entry point: `python -m phd_search <command>`."""
from __future__ import annotations

import asyncio
import csv
from datetime import date
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from . import config as cfg
from .core import store

app = typer.Typer(help="Scrape funded UK PhD studentships and serve a local search app.")
console = Console()


@app.command("init-db")
def init_db_cmd():
    """Create the SQLite schema (idempotent)."""
    store.init_db()
    p = cfg.db_path()
    console.print(f"[green]Created[/green] database at [bold]{p}[/bold]")
    conn = store.connect()
    try:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        console.print(f"Tables: {', '.join(tables)}")
    finally:
        conn.close()


@app.command("load-seed")
def load_seed_cmd():
    """Load the HEI universe (HESA + OfS) and mission groups into the universities table."""
    from .seed import seed_merge

    cfg.clear_caches()
    n = seed_merge.load_all()
    conn = store.connect()
    try:
        t = Table("country", "count")
        for r in conn.execute("SELECT country, COUNT(*) c FROM universities GROUP BY country ORDER BY c DESC"):
            t.add_row(r["country"], str(r["c"]))
        console.print(t)
    finally:
        conn.close()
    console.print(f"[green]Loaded[/green] {n} universities.")


@app.command("scrape")
def scrape_cmd(
    sources: list[str] = typer.Argument(None, help="Sources to scrape (e.g. jobs.ac.uk sgsss). "
                                                    "Omit for all enabled."),
    refresh: bool = typer.Option(False, "--refresh", help="Bypass the disk cache."),
):
    """Run one or more source scrapers and upsert results."""
    from .core import runner

    runs = asyncio.run(runner.scrape_sources(sources or None, refresh=refresh))
    if not runs:
        console.print("[yellow]No matching enabled sources.[/yellow]")
        return
    for run in runs:
        console.rule(f"[bold]{run.source}[/bold]")
        if run.errors:
            console.print(f"[red]FAIL[/red] {run.source}: {run.error_log[0]['msg'] if run.error_log else 'error'}")
        else:
            console.print(
                f"[green]OK[/green] {run.source}: {run.studentships_new} new, "
                f"{run.studentships_upserted} upserted, {run.urls_fetched} fetched, "
                f"{run.errors} errors"
            )


@app.command("enrich-supervisors")
def enrich_supervisors_cmd(refresh: bool = typer.Option(False, "--refresh")):
    """Two-hop scrape to fill supervisor email + expertise from profile pages."""
    from .core.supervisor_enrich import enrich_all

    n = asyncio.run(enrich_all(refresh=refresh))
    console.print(f"[green]Enriched[/green] {n} supervisors.")


@app.command("harvest-supervisors")
def harvest_supervisors_cmd(refresh: bool = typer.Option(False, "--refresh")):
    """Mine each studentship's detail/project page for supervisor name/email/profile.

    Run before `enrich-supervisors`: this first hop captures supervisor emails embedded
    in advert/project pages (e.g. jobs.ac.uk descriptions) and any staff-profile links;
    enrich-supervisors then fills expertise from those profile pages.
    """
    from .core.supervisor_enrich import harvest_from_projects

    n = asyncio.run(harvest_from_projects(refresh=refresh))
    console.print(f"[green]Harvested[/green] {n} studentships with supervisor info.")


@app.command("repair-supervisors")
def repair_supervisors_cmd(refresh: bool = typer.Option(False, "--refresh")):
    """Recover real supervisor names where a source grabbed a non-person link as the name.

    Fetches staff-profile pages to read the heading name, or derives a name from a
    firstname.lastname email; drops supervisors with no recoverable name. Also cleans
    malformed emails (e.g. trailing '.%20Please').
    """
    from .core.supervisor_enrich import repair_supervisor_names

    summary = asyncio.run(repair_supervisor_names(refresh=refresh))
    console.print(
        f"[green]Repaired[/green] {summary['renamed']} names, "
        f"cleaned {summary['emails_cleaned']} emails, deleted {summary['deleted']} unusable."
    )


@app.command("expire")
def expire_cmd():
    """Mark studentships not seen this run as closed/expired."""
    from .core import runner

    changed = asyncio.run(runner.expire())
    console.print(f"[yellow]Marked[/yellow] {changed} rows closed/expired.")


@app.command("stats")
def stats_cmd():
    """Print summary statistics."""
    conn = store.connect()
    try:
        s = store.stats(conn)
    finally:
        conn.close()
    for k, v in s.items():
        if isinstance(v, dict):
            console.print(f"[bold]{k}[/bold]")
            for kk, vv in v.items():
                console.print(f"  {kk}: {vv}")
        else:
            console.print(f"[bold]{k}[/bold]: {v}")


@app.command("serve")
def serve_cmd(
    host: str = typer.Option("127.0.0.1", help="Bind host (keep 127.0.0.1 for local-only)."),
    port: int = typer.Option(8000),
):
    """Serve the local web app."""
    import uvicorn

    console.print(f"[bold]Serving[/bold] on http://{host}:{port} (local only)")
    uvicorn.run("phd_search.webapp.app:app", host=host, port=port, reload=False)


@app.command("export-csv")
def export_csv_cmd(
    out: Path = typer.Option(Path("phd_studentships.csv")),
    open_only: bool = typer.Option(True, "--all/--open-only", help="Export all or only open rows."),
):
    """Export studentships to CSV for personal use. Includes a warning header.

    Joins the supervisors table so supervisor_name/email/expertise/profile_url are
    included. Per the project's privacy stance, supervisor emails are for personal search
    use only — the warning header reminds you not to redistribute this file.
    """
    where = "s.status='open'" if open_only else "1=1"
    conn = store.connect()
    try:
        rows = conn.execute(
            f"""SELECT s.*, sup.email AS supervisor_email,
                      sup.expertise AS supervisor_expertise,
                      sup.profile_url AS supervisor_profile_url
               FROM studentships s
               LEFT JOIN supervisors sup ON s.supervisor_id=sup.id
               WHERE {where}"""
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        console.print("[yellow]No rows to export.[/yellow]")
        return
    cols = rows[0].keys()
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([f"# PERSONAL USE ONLY — do not redistribute. Exported {date.today()}"])
        w.writerow(cols)
        for r in rows:
            w.writerow([r[c] for c in cols])
    console.print(f"[green]Exported[/green] {len(rows)} rows to {out}")


@app.command("refresh")
def refresh_cmd(refresh: bool = typer.Option(False, "--refresh", help="Bypass the disk cache.")):
    """Full re-run: scrape all enabled sources, harvest + enrich supervisors, then expire.

    This is the command to run each recruitment cycle. Re-runs without --refresh hit the
    disk cache (no politeness cost), update last_seen on every surviving row, and flip
    adverts whose deadlines have passed to 'expired' / unseen ones to 'closed'.
    """
    from .core import runner

    summary = asyncio.run(runner.refresh(refresh=refresh))
    for run in summary["runs"]:
        console.rule(f"[bold]{run['source']}[/bold]")
        if run["errors"]:
            console.print(f"[red]FAIL[/red] {run['source']}: {run['error_log'][0]['msg'] if run['error_log'] else 'error'}")
        else:
            console.print(
                f"[green]OK[/green] {run['source']}: {run['studentships_new']} new, "
                f"{run['studentships_upserted']} upserted, {run['urls_fetched']} fetched"
            )
    console.rule("[bold]harvest-supervisors[/bold]")
    console.print(f"[green]Harvested[/green] {summary['harvested']} studentships with supervisor info.")
    console.rule("[bold]enrich-supervisors[/bold]")
    console.print(f"[green]Enriched[/green] {summary['enriched']} supervisors.")
    console.rule("[bold]expire[/bold]")
    console.print(f"[yellow]Marked[/yellow] {summary['expired']} rows closed/expired.")
    console.print("[bold green]Refresh complete.[/bold green]")


@app.command("schedule")
def schedule_cmd(
    at: str = typer.Option("06:00", help="Local time HH:MM to run the daily refresh."),
    once: bool = typer.Option(False, "--once", help="Run a single refresh now and exit."),
):
    """Run `refresh` on a daily schedule (off by default — invoke explicitly).

    Blocks the terminal and runs `refresh` once per day at the given local time. Uses
    only the stdlib (no APScheduler dependency). Stop with Ctrl-C. Pass --once to do a
    single refresh immediately. Re-runs hit the disk cache, so a daily tick is cheap.
    """
    import time
    from datetime import datetime, timedelta

    def _do_refresh() -> None:
        try:
            refresh_cmd(refresh=False)
        except Exception as e:  # noqa: BLE001  (a scheduled tick must not kill the loop)
            console.print(f"[red]refresh failed:[/red] {e}")

    if once:
        _do_refresh()
        return

    hh, _, mm = at.partition(":")
    target_h, target_m = int(hh), int(mm)
    console.print(
        f"[bold]Scheduling[/bold] daily refresh at {target_h:02d}:{target_m:02d} local. "
        "Ctrl-C to stop."
    )
    while True:
        now = datetime.now()
        nxt = now.replace(hour=target_h, minute=target_m, second=0, microsecond=0)
        if nxt <= now:
            nxt = nxt + timedelta(days=1)
        wait_s = (nxt - now).total_seconds()
        console.print(f"Next refresh at {nxt.isoformat()} (in {wait_s:.0f}s).")
        time.sleep(wait_s)
        _do_refresh()


@app.command("manual-findaphd")
def manual_findaphd_cmd():
    """Print FindAPhD URLs to paste into a browser (manual fallback when Cloudflare blocks)."""
    from .sources.findaphd import manual_urls

    for u in manual_urls():
        console.print(u)


def main():
    app()


if __name__ == "__main__":
    main()