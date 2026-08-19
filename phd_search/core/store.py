"""SQLite schema, migrations, and upsert/query helpers."""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import db_path
from .models import FundingInfo, SourceRun, Studentship, Supervisor, University
from .normalize import dedupe_key, title_norm

SCHEMA = """
CREATE TABLE IF NOT EXISTS universities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instid TEXT UNIQUE,
    ukprn TEXT,
    name TEXT NOT NULL,
    name_aliases TEXT,            -- JSON array
    country TEXT NOT NULL,
    england_region TEXT,
    web_address TEXT,
    degree_awarding INTEGER,     -- 0/1/NULL
    mission_group TEXT,
    partner_of INTEGER REFERENCES universities(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS disciplines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    keywords TEXT                -- JSON array
);

CREATE TABLE IF NOT EXISTS supervisors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT,
    profile_url TEXT,
    expertise TEXT,
    university_id INTEGER REFERENCES universities(id),
    source_url TEXT,
    last_seen TEXT NOT NULL,
    UNIQUE(name, profile_url)
);

CREATE TABLE IF NOT EXISTS studentships (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    title_norm TEXT NOT NULL,
    university_id INTEGER REFERENCES universities(id),
    university_name TEXT NOT NULL,
    country TEXT NOT NULL,
    project_url TEXT NOT NULL,
    apply_url TEXT,
    funding_status TEXT,
    funding_source TEXT,
    funding_amount TEXT,
    funding_amount_gbp REAL,
    deadline TEXT,               -- ISO date or raw string
    supervisor_id INTEGER REFERENCES supervisors(id),
    supervisor_name TEXT,
    source TEXT NOT NULL,
    raw_json TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',  -- open | closed | expired
    deadline_passed_at TEXT,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS studentship_disciplines (
    studentship_id INTEGER NOT NULL REFERENCES studentships(id) ON DELETE CASCADE,
    discipline_id INTEGER NOT NULL REFERENCES disciplines(id) ON DELETE CASCADE,
    confidence REAL NOT NULL,
    PRIMARY KEY (studentship_id, discipline_id)
);

CREATE TABLE IF NOT EXISTS shortlist (
    studentship_id INTEGER PRIMARY KEY REFERENCES studentships(id) ON DELETE CASCADE,
    starred INTEGER NOT NULL DEFAULT 0 CHECK (starred IN (0,1)),
    comment TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT,
    finished_at TEXT,
    command TEXT,
    source TEXT,
    urls_fetched INTEGER DEFAULT 0,
    studentships_upserted INTEGER DEFAULT 0,
    studentships_new INTEGER DEFAULT 0,
    studentships_closed INTEGER DEFAULT 0,
    errors INTEGER DEFAULT 0,
    error_log TEXT                  -- JSON array
);

CREATE TABLE IF NOT EXISTS funding_info (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hei_name TEXT NOT NULL,
    country TEXT,
    title TEXT NOT NULL,
    funding_body TEXT,
    description TEXT,
    is_phd_relevant INTEGER NOT NULL DEFAULT 0,
    eligible_countries TEXT,        -- JSON array
    eligible_disciplines TEXT,      -- JSON array
    eligibility_conditions TEXT,    -- JSON array
    application_deadline TEXT,
    application_url TEXT,
    funding_amount TEXT,
    duration TEXT,
    page_url TEXT NOT NULL,
    source TEXT NOT NULL,
    raw_json TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open'
);

CREATE TABLE IF NOT EXISTS studentship_funding_info (
    studentship_id INTEGER NOT NULL REFERENCES studentships(id) ON DELETE CASCADE,
    funding_info_id INTEGER NOT NULL REFERENCES funding_info(id) ON DELETE CASCADE,
    match_reason TEXT NOT NULL DEFAULT 'discipline_country_eligibility',  -- e.g., explicit_title_match, discipline_country_eligibility
    PRIMARY KEY (studentship_id, funding_info_id)
);

CREATE INDEX IF NOT EXISTS idx_funding_info_hei ON funding_info(hei_name);
CREATE INDEX IF NOT EXISTS idx_funding_info_status ON funding_info(status);
CREATE INDEX IF NOT EXISTS idx_shortlist_starred ON shortlist(starred);
CREATE INDEX IF NOT EXISTS idx_studentships_country ON studentships(country);
CREATE INDEX IF NOT EXISTS idx_studentships_uni ON studentships(university_name);
CREATE INDEX IF NOT EXISTS idx_studentships_source ON studentships(source);
CREATE INDEX IF NOT EXISTS idx_studentships_deadline ON studentships(deadline);
CREATE INDEX IF NOT EXISTS idx_studentships_status ON studentships(status);
CREATE INDEX IF NOT EXISTS idx_supervisors_email ON supervisors(email);
"""

# Map canonical field name -> discipline_id is done at query time via this table.


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


_URL_KEYS = ("urls", "source_urls", "listing_url", "project_url", "apply_url")


def _stamp_source(raw: dict[str, Any], source: str) -> dict[str, Any]:
    """Return raw with `source` and `sources` recorded, so a later cross-source merge can
    attribute the first-seen source. Does not mutate the caller's dict."""
    out = {**raw, "source": source}
    out.setdefault("sources", [source])
    return out


def _merge_raw(existing_json: str, new: dict[str, Any], new_source: str) -> dict[str, Any]:
    """Merge a new source's raw dict into the existing raw_json for a dedupe conflict.

    URL-bearing keys are unioned (de-duped, order-preserving); ``sources`` accumulates every
    contributing source name; other keys take the existing value if present, else the new one.
    """
    try:
        existing = json.loads(existing_json) if existing_json else {}
    except json.JSONDecodeError:
        existing = {}
    merged: dict[str, Any] = {**new, **existing}  # existing wins for scalars

    sources: list[str] = list(existing.get("sources", []))
    if new_source and new_source not in sources:
        sources.append(new_source)
    if existing.get("source") and existing["source"] not in sources:
        sources.insert(0, existing["source"])
    if sources:
        merged["sources"] = sources

    for key in _URL_KEYS:
        ev = existing.get(key)
        nv = new.get(key)
        if ev is None and nv is None:
            continue
        parts: list[str] = []
        for v in (ev, nv):
            if isinstance(v, list):
                parts.extend(str(x) for x in v)
            elif isinstance(v, str) and v:
                parts.append(v)
        # de-dup, preserve order
        seen: set[str] = set()
        uniq = [x for x in parts if not (x in seen or seen.add(x))]
        if uniq:
            merged[key] = uniq if (isinstance(ev, list) or isinstance(nv, list)) else uniq[0]
    return merged


def connect(path: Path | None = None) -> sqlite3.Connection:
    p = str(path or db_path())
    conn = sqlite3.connect(p)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(path: Path | None = None) -> None:
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def ensure_shortlist_table(conn: sqlite3.Connection) -> None:
    """Idempotent migration: add the shortlist table to databases from older schema versions."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS shortlist (
            studentship_id INTEGER PRIMARY KEY REFERENCES studentships(id) ON DELETE CASCADE,
            starred INTEGER NOT NULL DEFAULT 0 CHECK (starred IN (0,1)),
            comment TEXT,
            updated_at TEXT NOT NULL
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_shortlist_starred ON shortlist(starred)")
    conn.commit()


def relax_country_check(conn: sqlite3.Connection) -> None:
    """Idempotent migration: remove the hard-coded country CHECK constraint.

    SQLite does not support ALTER TABLE DROP CONSTRAINT, so we recreate the table
    if an old CHECK remains. Country values are now validated via configuration.
    """
    # If the table was created with the new schema, the check is already absent.
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='studentships'"
    ).fetchone()
    if not row or "CHECK (country IN" not in (row["sql"] or ""):
        return
    # Ensure referenced tables exist before recreating studentships.
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS universities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            instid TEXT UNIQUE,
            ukprn TEXT,
            name TEXT NOT NULL,
            name_aliases TEXT,
            country TEXT NOT NULL,
            england_region TEXT,
            web_address TEXT,
            degree_awarding INTEGER,
            mission_group TEXT,
            partner_of INTEGER REFERENCES universities(id),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS supervisors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT,
            profile_url TEXT,
            expertise TEXT,
            university_id INTEGER REFERENCES universities(id),
            source_url TEXT,
            last_seen TEXT NOT NULL
        );
        """
    )
    conn.executescript(
        """
        PRAGMA foreign_keys=OFF;
        BEGIN;
        CREATE TABLE studentships_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dedupe_key TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL,
            title_norm TEXT NOT NULL,
            university_id INTEGER REFERENCES universities(id),
            university_name TEXT NOT NULL,
            country TEXT NOT NULL,
            project_url TEXT NOT NULL,
            apply_url TEXT,
            funding_status TEXT,
            funding_source TEXT,
            funding_amount TEXT,
            funding_amount_gbp REAL,
            deadline TEXT,
            supervisor_id INTEGER REFERENCES supervisors(id),
            supervisor_name TEXT,
            source TEXT NOT NULL,
            raw_json TEXT,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            deadline_passed_at TEXT,
            notes TEXT
        );
        INSERT INTO studentships_new SELECT * FROM studentships;
        DROP TABLE studentships;
        ALTER TABLE studentships_new RENAME TO studentships;
        CREATE INDEX IF NOT EXISTS idx_studentships_country ON studentships(country);
        CREATE INDEX IF NOT EXISTS idx_studentships_uni ON studentships(university_name);
        CREATE INDEX IF NOT EXISTS idx_studentships_source ON studentships(source);
        CREATE INDEX IF NOT EXISTS idx_studentships_deadline ON studentships(deadline);
        CREATE INDEX IF NOT EXISTS idx_studentships_status ON studentships(status);
        CREATE INDEX IF NOT EXISTS idx_supervisors_email ON supervisors(email);
        COMMIT;
        PRAGMA foreign_keys=ON;
        """
    )
    conn.commit()


@contextmanager
def transaction(conn: sqlite3.Connection):
    """Context manager that commits on success, rolls back on exception."""
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# --- Discipline helpers -----------------------------------------------------

def upsert_disciplines(conn: sqlite3.Connection, fields: Iterable[tuple[str, list[str]]]) -> None:
    """fields: iterable of (name, keywords)."""
    for name, keywords in fields:
        conn.execute(
            "INSERT INTO disciplines(name, keywords) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET keywords=excluded.keywords",
            (name, json.dumps(keywords)),
        )
    conn.commit()


def discipline_id_map(conn: sqlite3.Connection) -> dict[str, int]:
    return {row["name"]: row["id"] for row in conn.execute("SELECT id, name FROM disciplines")}


# --- Universities ----------------------------------------------------------

def upsert_university(conn: sqlite3.Connection, uni: University) -> int:
    now = _now()
    row = conn.execute("SELECT id FROM universities WHERE instid = ?", (uni.instid,)).fetchone()
    if row:
        conn.execute(
            """UPDATE universities SET ukprn=?, name=?, name_aliases=?, country=?,
               england_region=?, web_address=?, degree_awarding=?, mission_group=?, updated_at=?
               WHERE id=?""",
            (
                uni.ukprn, uni.name, json.dumps(list(uni.name_aliases)), uni.country,
                uni.england_region, uni.web_address,
                int(uni.degree_awarding) if uni.degree_awarding is not None else None,
                uni.mission_group, now, row["id"],
            ),
        )
        return row["id"]
    cur = conn.execute(
        """INSERT INTO universities
           (instid, ukprn, name, name_aliases, country, england_region, web_address,
            degree_awarding, mission_group, partner_of, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            uni.instid, uni.ukprn, uni.name, json.dumps(list(uni.name_aliases)), uni.country,
            uni.england_region, uni.web_address,
            int(uni.degree_awarding) if uni.degree_awarding is not None else None,
            uni.mission_group, None, now, now,
        ),
    )
    return cur.lastrowid


def resolve_university_id(conn: sqlite3.Connection, name: str) -> int | None:
    """Match a raw university name against the universities table (exact, then alias)."""
    if not name:
        return None
    row = conn.execute("SELECT id FROM universities WHERE name = ?", (name,)).fetchone()
    if row:
        return row["id"]
    # Fuzzy match against aliases + names.
    for r in conn.execute("SELECT id, name, name_aliases FROM universities").fetchall():
        aliases = json.loads(r["name_aliases"] or "[]")
        candidates = [r["name"]] + aliases
        for c in candidates:
            if _names_match(c, name):
                return r["id"]
    return None


def _names_match(a: str, b: str) -> bool:
    from .normalize import fuzzy_match
    return fuzzy_match(a, b)


# --- Supervisors -----------------------------------------------------------

def upsert_supervisor(conn: sqlite3.Connection, sup: Supervisor, university_id: int | None = None) -> int:
    now = _now()
    profile_url = sup.profile_url or ""
    row = conn.execute(
        "SELECT id FROM supervisors WHERE name=? AND COALESCE(profile_url,'')=?",
        (sup.name, profile_url),
    ).fetchone()
    if row:
        conn.execute(
            """UPDATE supervisors SET email=COALESCE(?, email), expertise=COALESCE(?, expertise),
               university_id=COALESCE(?, university_id), source_url=COALESCE(?, source_url),
               last_seen=? WHERE id=?""",
            (sup.email, sup.expertise, university_id, sup.source_url, now, row["id"]),
        )
        return row["id"]
    cur = conn.execute(
        """INSERT INTO supervisors (name, email, profile_url, expertise, university_id, source_url, last_seen)
           VALUES (?,?,?,?,?,?,?)""",
        (sup.name, sup.email, sup.profile_url, sup.expertise, university_id, sup.source_url, now),
    )
    return cur.lastrowid


# --- Studentships ----------------------------------------------------------

def upsert_studentship(
    conn: sqlite3.Connection,
    s: Studentship,
    university_id: int | None = None,
    supervisor_id: int | None = None,
    disciplines: Iterable[tuple[str, float]] = (),
) -> tuple[bool, int]:
    """Upsert by dedupe_key. Returns (is_new, studentship_id). Updates last_seen on conflict."""
    now = _now()
    key = dedupe_key(
        s.university_name, s.title, s.supervisor_name, s.deadline, extra=s.dedupe_hint
    )
    existing = conn.execute("SELECT id FROM studentships WHERE dedupe_key=?", (key,)).fetchone()

    if existing:
        # Cross-source dedupe: when two sources resolve to the same dedupe_key, merge rather
        # than overwrite. Scalar fields use COALESCE (keep existing non-null, fill gaps from
        # the new row); the original `source` is preserved (first-seen); raw_json is merged so
        # URL lists from both sources survive and `sources` records every contributing source.
        merged_raw = _merge_raw(
            conn.execute("SELECT raw_json FROM studentships WHERE id=?", (existing["id"],)).fetchone()[0],
            s.raw,
            s.source,
        )
        conn.execute(
            """UPDATE studentships SET
               title=?, title_norm=?, university_id=COALESCE(?, university_id),
               university_name=?, country=?, project_url=?, apply_url=COALESCE(?, apply_url),
               funding_status=COALESCE(?, funding_status), funding_source=COALESCE(?, funding_source),
               funding_amount=COALESCE(?, funding_amount),
               funding_amount_gbp=COALESCE(?, funding_amount_gbp),
               deadline=COALESCE(?, deadline),
               supervisor_id=COALESCE(?, supervisor_id),
               supervisor_name=COALESCE(?, supervisor_name),
               raw_json=?, last_seen=?, status=CASE WHEN ?='open' THEN 'open' ELSE status END
               WHERE id=?""",
            (
                s.title, title_norm(s.title), university_id, s.university_name, s.country,
                s.project_url, s.apply_url, s.funding_status, s.funding_source, s.funding_amount,
                s.funding_amount_gbp, s.deadline, supervisor_id, s.supervisor_name,
                json.dumps(merged_raw), now, "open", existing["id"],
            ),
        )
        sid = existing["id"]
        is_new = False
    else:
        cur = conn.execute(
            """INSERT INTO studentships
               (dedupe_key, title, title_norm, university_id, university_name, country,
                project_url, apply_url, funding_status, funding_source, funding_amount,
                funding_amount_gbp, deadline, supervisor_id, supervisor_name, source, raw_json,
                first_seen, last_seen, status)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'open')""",
            (
                key, s.title, title_norm(s.title), university_id, s.university_name, s.country,
                s.project_url, s.apply_url, s.funding_status, s.funding_source, s.funding_amount,
                s.funding_amount_gbp, s.deadline, supervisor_id, s.supervisor_name,
                s.source, json.dumps(_stamp_source(s.raw, s.source)), now, now,
            ),
        )
        sid = cur.lastrowid
        is_new = True

    # Discipline tags (replace on each upsert).
    conn.execute("DELETE FROM studentship_disciplines WHERE studentship_id=?", (sid,))
    if disciplines:
        dmap = discipline_id_map(conn)
        for name, conf in disciplines:
            did = dmap.get(name)
            if did:
                conn.execute(
                    "INSERT OR IGNORE INTO studentship_disciplines (studentship_id, discipline_id, confidence) VALUES (?,?,?)",
                    (sid, did, conf),
                )
    return is_new, sid


# --- Shortlist -------------------------------------------------------------

def get_shortlist(conn: sqlite3.Connection, studentship_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT studentship_id, starred, comment, updated_at FROM shortlist WHERE studentship_id=?",
        (studentship_id,),
    ).fetchone()
    return dict(row) if row else None


def set_shortlist(
    conn: sqlite3.Connection,
    studentship_id: int,
    starred: bool | None = None,
    comment: str | None = None,
) -> dict[str, Any]:
    """Upsert a shortlist entry. Only updates fields that are explicitly provided."""
    now = _now()
    existing = conn.execute(
        "SELECT starred, comment FROM shortlist WHERE studentship_id=?", (studentship_id,)
    ).fetchone()
    if existing:
        updates: list[str] = []
        params: list[Any] = []
        if starred is not None:
            updates.append("starred=?")
            params.append(int(bool(starred)))
        if comment is not None:
            updates.append("comment=?")
            params.append(comment)
        if updates:
            updates.append("updated_at=?")
            params.append(now)
            params.append(studentship_id)
            conn.execute(
                f"UPDATE shortlist SET {', '.join(updates)} WHERE studentship_id=?", params
            )
    else:
        conn.execute(
            """INSERT INTO shortlist (studentship_id, starred, comment, updated_at)
               VALUES (?, ?, ?, ?)""",
            (studentship_id, int(bool(starred)) if starred is not None else 0, comment or "", now),
        )
    conn.commit()
    row = get_shortlist(conn, studentship_id)
    assert row is not None
    return row


def list_shortlisted(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all starred studentships joined with supervisor and shortlist comment."""
    rows = conn.execute(
        """SELECT s.*, sh.starred, sh.comment, sh.updated_at,
                  sup.email AS supervisor_email, sup.expertise AS supervisor_expertise,
                  sup.profile_url AS supervisor_profile_url,
                  (SELECT GROUP_CONCAT(d.name, '; ')
                     FROM studentship_disciplines sd
                     JOIN disciplines d ON d.id = sd.discipline_id
                    WHERE sd.studentship_id = s.id) AS disciplines_csv
           FROM shortlist sh
           JOIN studentships s ON s.id = sh.studentship_id
           LEFT JOIN supervisors sup ON sup.id = s.supervisor_id
           WHERE sh.starred = 1
           ORDER BY s.deadline IS NULL, s.deadline ASC, s.last_seen DESC"""
    ).fetchall()
    return [dict(r) for r in rows]


# --- Status sweep ----------------------------------------------------------

def expire_unseen(
    conn: sqlite3.Connection, run_started_at: str, today_iso: str, source: str | None = None
) -> int:
    """Mark studentships not re-seen this run as closed/expired. Returns count changed.

    If ``source`` is provided, only rows from that source are touched.
    """
    if source:
        where_clause = "source=? AND last_seen < ? AND status='open'"
        params = (today_iso, today_iso, today_iso, source, run_started_at)
    else:
        where_clause = "last_seen < ? AND status='open'"
        params = (today_iso, today_iso, today_iso, run_started_at)
    cur = conn.execute(
        f"""UPDATE studentships SET status=
           CASE WHEN deadline IS NOT NULL AND deadline < ? THEN 'expired' ELSE 'closed' END,
           deadline_passed_at=CASE WHEN deadline IS NOT NULL AND deadline < ? THEN ? ELSE deadline_passed_at END
           WHERE {where_clause}""",
        params,
    )
    conn.commit()
    return cur.rowcount


def expire_unseen_funding_info(
    conn: sqlite3.Connection, run_started_at: str, source: str | None = None
) -> int:
    """Mark funding-info rows not re-seen this run as closed. Returns count changed.

    If ``source`` is provided, only rows from that source are touched.
    """
    if source:
        cur = conn.execute(
            "UPDATE funding_info SET status='closed' WHERE source=? AND last_seen < ? AND status='open'",
            (source, run_started_at),
        )
    else:
        cur = conn.execute(
            "UPDATE funding_info SET status='closed' WHERE last_seen < ? AND status='open'",
            (run_started_at,),
        )
    conn.commit()
    return cur.rowcount


# --- Run log ---------------------------------------------------------------

def log_run(conn: sqlite3.Connection, run: SourceRun) -> None:
    conn.execute(
        """INSERT INTO run_log
           (started_at, finished_at, command, source, urls_fetched, studentships_upserted,
            studentships_new, studentships_closed, errors, error_log)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (
            run.started_at, run.finished_at or _now(), run.command, run.source,
            run.urls_fetched, run.studentships_upserted, run.studentships_new,
            run.studentships_closed, run.errors, json.dumps(run.error_log),
        ),
    )
    conn.commit()


# --- Funding info ----------------------------------------------------------

def upsert_funding_info(conn: sqlite3.Connection, f: FundingInfo) -> tuple[bool, int]:
    """Upsert by page_url. Returns (is_new, funding_info_id)."""
    now = _now()
    existing = conn.execute(
        "SELECT id FROM funding_info WHERE page_url=? AND hei_name=?",
        (f.page_url, f.university_name),
    ).fetchone()

    if existing:
        conn.execute(
            """UPDATE funding_info SET
               title=?, funding_body=COALESCE(?, funding_body), description=COALESCE(?, description),
               is_phd_relevant=?, eligible_countries=?, eligible_disciplines=?, eligibility_conditions=?,
               application_deadline=COALESCE(?, application_deadline),
               application_url=COALESCE(?, application_url),
               funding_amount=COALESCE(?, funding_amount),
               duration=COALESCE(?, duration),
               raw_json=?, last_seen=?, status=CASE WHEN ?='open' THEN 'open' ELSE status END
               WHERE id=?""",
            (
                f.title, f.funding_body, f.description,
                int(bool(f.is_phd_relevant)),
                json.dumps(list(f.eligible_countries)),
                json.dumps(list(f.eligible_disciplines)),
                json.dumps(list(f.eligibility_conditions)),
                f.application_deadline, f.application_url, f.funding_amount, f.duration,
                json.dumps(_stamp_source(f.raw, f.source)), now, "open", existing["id"],
            ),
        )
        return False, existing["id"]

    cur = conn.execute(
        """INSERT INTO funding_info
           (hei_name, country, title, funding_body, description, is_phd_relevant,
            eligible_countries, eligible_disciplines, eligibility_conditions,
            application_deadline, application_url, funding_amount, duration,
            page_url, source, raw_json, first_seen, last_seen, status)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'open')""",
        (
            f.university_name, f.country, f.title, f.funding_body, f.description,
            int(bool(f.is_phd_relevant)),
            json.dumps(list(f.eligible_countries)),
            json.dumps(list(f.eligible_disciplines)),
            json.dumps(list(f.eligibility_conditions)),
            f.application_deadline, f.application_url, f.funding_amount, f.duration,
            f.page_url, f.source, json.dumps(_stamp_source(f.raw, f.source)), now, now,
        ),
    )
    return True, cur.lastrowid


def ensure_funding_tables(conn: sqlite3.Connection) -> None:
    """Idempotent migration: add funding_info and studentship_funding_info tables."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS funding_info (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            hei_name TEXT NOT NULL,
            country TEXT,
            title TEXT NOT NULL,
            funding_body TEXT,
            description TEXT,
            is_phd_relevant INTEGER NOT NULL DEFAULT 0,
            eligible_countries TEXT,
            eligible_disciplines TEXT,
            eligibility_conditions TEXT,
            application_deadline TEXT,
            application_url TEXT,
            funding_amount TEXT,
            duration TEXT,
            page_url TEXT NOT NULL,
            source TEXT NOT NULL,
            raw_json TEXT,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open'
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS studentship_funding_info (
            studentship_id INTEGER NOT NULL REFERENCES studentships(id) ON DELETE CASCADE,
            funding_info_id INTEGER NOT NULL REFERENCES funding_info(id) ON DELETE CASCADE,
            match_reason TEXT NOT NULL DEFAULT 'discipline_country_eligibility',
            PRIMARY KEY (studentship_id, funding_info_id)
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_funding_info_hei ON funding_info(hei_name)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_funding_info_status ON funding_info(status)")
    conn.commit()


def link_studentship_funding(
    conn: sqlite3.Connection,
    studentship_id: int,
    funding_info_id: int,
    match_reason: str = "discipline_country_eligibility",
) -> None:
    conn.execute(
        """INSERT INTO studentship_funding_info (studentship_id, funding_info_id, match_reason)
           VALUES (?, ?, ?)
           ON CONFLICT(studentship_id, funding_info_id) DO UPDATE SET match_reason=excluded.match_reason""",
        (studentship_id, funding_info_id, match_reason),
    )
    conn.commit()


def get_funding_for_studentship(conn: sqlite3.Connection, studentship_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT f.*, sf.match_reason
           FROM studentship_funding_info sf
           JOIN funding_info f ON f.id = sf.funding_info_id
           WHERE sf.studentship_id = ? AND f.status = 'open'
           ORDER BY f.application_deadline IS NULL, f.application_deadline ASC""",
        (studentship_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_studentships_for_funding(conn: sqlite3.Connection, funding_info_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT s.*, sf.match_reason
           FROM studentship_funding_info sf
           JOIN studentships s ON s.id = sf.studentship_id
           WHERE sf.funding_info_id = ? AND s.status = 'open'
           ORDER BY s.deadline IS NULL, s.deadline ASC""",
        (funding_info_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def list_funding_info(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT f.*,
                  (SELECT COUNT(*) FROM studentship_funding_info sf WHERE sf.funding_info_id = f.id) AS linked_count
           FROM funding_info f
           WHERE f.status = 'open'
           ORDER BY f.application_deadline IS NULL, f.application_deadline ASC, f.title ASC"""
    ).fetchall()
    return [dict(r) for r in rows]


def get_funding_info(conn: sqlite3.Connection, funding_info_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT f.*,
                  (SELECT COUNT(*) FROM studentship_funding_info sf WHERE sf.funding_info_id = f.id) AS linked_count
           FROM funding_info f
           WHERE f.id = ?""",
        (funding_info_id,),
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["eligible_countries"] = json.loads(d.get("eligible_countries") or "[]")
    d["eligible_disciplines"] = json.loads(d.get("eligible_disciplines") or "[]")
    d["eligibility_conditions"] = json.loads(d.get("eligibility_conditions") or "[]")
    return d


def recompute_funding_links(conn: sqlite3.Connection) -> int:
    """Clear and rebuild potential studentship->funding_info links.

    Links are created when:
      * the funding row is PhD-relevant and open, and
      * the studentship's university matches the funding HEI, and
      * either an eligible discipline overlaps with the studentship's disciplines
        (or the funding page lists no specific disciplines, in which case it is
        treated as a university-wide potential match).
    """
    conn.execute("DELETE FROM studentship_funding_info")

    funding_rows = conn.execute(
        """SELECT id, hei_name, country, eligible_disciplines
           FROM funding_info
           WHERE status = 'open' AND is_phd_relevant = 1"""
    ).fetchall()
    if not funding_rows:
        conn.commit()
        return 0

    studentship_rows = conn.execute(
        """SELECT s.id, s.university_name, s.country,
                  GROUP_CONCAT(d.name, ';') AS disciplines
           FROM studentships s
           LEFT JOIN studentship_disciplines sd ON sd.studentship_id = s.id
           LEFT JOIN disciplines d ON d.id = sd.discipline_id
           WHERE s.status = 'open'
           GROUP BY s.id"""
    ).fetchall()

    links = 0
    for f in funding_rows:
        fund_disciplines = json.loads(f["eligible_disciplines"] or "[]")
        for s in studentship_rows:
            if not _names_match(f["hei_name"], s["university_name"]):
                continue
            if f["country"] and f["country"] != s["country"]:
                continue
            stud_disciplines = [d for d in (s["disciplines"] or "").split(";") if d]
            reason = _funding_match_reason(stud_disciplines, fund_disciplines)
            if reason:
                link_studentship_funding(conn, s["id"], f["id"], reason)
                links += 1

    conn.commit()
    return links


def _funding_match_reason(
    studentship_disciplines: list[str],
    funding_disciplines: list[str],
) -> str | None:
    """Return a match reason if a funding row should link to a studentship."""
    if funding_disciplines:
        for fd in funding_disciplines:
            nf = _norm_field(fd)
            if len(nf) < 3:
                continue
            for sd in studentship_disciplines:
                ns = _norm_field(sd)
                if not ns:
                    continue
                if nf in ns or ns in nf:
                    return "discipline_match"
                f_tokens = {t for t in nf.split() if len(t) > 3}
                s_tokens = {t for t in ns.split() if len(t) > 3}
                if f_tokens & s_tokens:
                    return "discipline_match"
        return None
    # No specific disciplines listed: treat as a university-wide potential match.
    return "university_wide"


def _norm_field(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    return {
        "studentships_total": conn.execute("SELECT COUNT(*) FROM studentships").fetchone()[0],
        "studentships_open": conn.execute("SELECT COUNT(*) FROM studentships WHERE status='open'").fetchone()[0],
        "by_source": {r["source"]: r["c"] for r in conn.execute(
            "SELECT source, COUNT(*) c FROM studentships GROUP BY source ORDER BY c DESC")},
        "by_country": {r["country"]: r["c"] for r in conn.execute(
            "SELECT country, COUNT(*) c FROM studentships GROUP BY country")},
        "supervisors_with_email": conn.execute(
            "SELECT COUNT(*) FROM supervisors WHERE email IS NOT NULL").fetchone()[0],
        "universities_total": conn.execute("SELECT COUNT(*) FROM universities").fetchone()[0],
    }