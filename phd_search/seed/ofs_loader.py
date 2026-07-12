"""Enrich universities with OfS provider-level data (web address + degree-awarding powers).

The OfS provider-level CSV is large and its URL changes; if no CSV is present at
data/ofs_providers.csv (or configured in settings), this is a no-op. The HESA loader
provides the core universe, so OfS is purely additive enrichment.
"""
from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

from ..config import data_dir, settings


def _ofs_path() -> Path | None:
    p = Path(settings().get("ofs_csv_path", "data/ofs_providers.csv"))
    if not p.is_absolute():
        p = data_dir() / "ofs_providers.csv"
    return p if p.exists() else None


def enrich(conn: sqlite3.Connection) -> int:
    """Update universities with web_address + degree_awarding from OfS CSV. Returns count updated."""
    path = _ofs_path()
    if path is None:
        return 0
    # Load UKPRN -> (web_address, degree_awarding) map. Column names vary; match heuristically.
    by_ukprn: dict[str, dict] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            ukprn = row.get("UKPRN") or row.get("ukprn")
            if not ukprn:
                continue
            web = row.get("Web address") or row.get("WEB_ADDRESS") or row.get("web_address")
            dap_raw = row.get("Degree awarding powers") or row.get("Degree_awarding_powers") or ""
            has_research = "research" in (dap_raw or "").lower()
            by_ukprn[str(ukprn).strip()] = {"web": web, "research": has_research}

    updated = 0
    for r in conn.execute("SELECT id, ukprn FROM universities WHERE ukprn IS NOT NULL").fetchall():
        info = by_ukprn.get(r["ukprn"])
        if not info:
            continue
        conn.execute(
            "UPDATE universities SET web_address=COALESCE(?, web_address), "
            "degree_awarding=COALESCE(?, degree_awarding) WHERE id=?",
            (info["web"], int(info["research"]) if info["research"] else None, r["id"]),
        )
        updated += 1
    return updated