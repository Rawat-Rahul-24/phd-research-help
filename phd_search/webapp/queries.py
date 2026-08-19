"""Web-app-specific parameterized queries over the SQLite store."""
from __future__ import annotations

import sqlite3
from typing import Any

from ..config import enabled_countries


def query_studentships(
    conn: sqlite3.Connection,
    *,
    search: str | None = None,
    country: str | None = None,
    university: str | None = None,
    discipline: str | None = None,
    deadline_from: str | None = None,
    deadline_to: str | None = None,
    source: str | None = None,
    funding_only: bool = False,
    allowed_countries: list[str] | None = None,
    limit: int = 500,
    offset: int = 0,
) -> list[dict[str, Any]]:
    where = ["s.status = 'open'"]
    params: list[Any] = []
    joins = ""

    countries = allowed_countries if allowed_countries is not None else enabled_countries()
    if countries:
        placeholders = ",".join("?" for _ in countries)
        where.append(f"s.country IN ({placeholders})")
        params.extend(countries)

    if search:
        where.append("(s.title LIKE ? OR s.university_name LIKE ? OR s.supervisor_name LIKE ?)")
        like = f"%{search}%"
        params += [like, like, like]
    if country:
        where.append("s.country = ?")
        params.append(country)
    if university:
        where.append("s.university_name = ?")
        params.append(university)
    if source:
        where.append("s.source = ?")
        params.append(source)
    if deadline_from:
        where.append("(s.deadline IS NULL OR s.deadline >= ?)")
        params.append(deadline_from)
    if deadline_to:
        where.append("s.deadline <= ?")
        params.append(deadline_to)
    if discipline:
        joins = "JOIN studentship_disciplines sd ON sd.studentship_id = s.id JOIN disciplines d ON d.id = sd.discipline_id"
        where.append("d.name = ?")
        params.append(discipline)
    if funding_only:
        where.append("(s.funding_status IS NOT NULL OR s.funding_source IS NOT NULL)")

    count_sql = f"""
        SELECT COUNT(DISTINCT s.id) AS total
        FROM studentships s
        {joins}
        WHERE {' AND '.join(where)}
    """
    total = conn.execute(count_sql, list(params)).fetchone()["total"]

    sql = f"""
        SELECT s.*, sup.email AS supervisor_email, sup.expertise AS supervisor_expertise,
               sup.profile_url AS supervisor_profile_url,
               COALESCE(sh.starred, 0) AS starred, sh.comment,
               (SELECT GROUP_CONCAT(d.name, '; ')
                  FROM studentship_disciplines sd
                  JOIN disciplines d ON d.id = sd.discipline_id
                 WHERE sd.studentship_id = s.id) AS disciplines_csv
        FROM studentships s
        {joins}
        LEFT JOIN supervisors sup ON sup.id = s.supervisor_id
        LEFT JOIN shortlist sh ON sh.studentship_id = s.id
        WHERE {' AND '.join(where)}
        GROUP BY s.id
        ORDER BY s.deadline IS NULL, s.deadline ASC, s.last_seen DESC
        LIMIT ? OFFSET ?
    """
    params += [limit, offset]
    rows = conn.execute(sql, params).fetchall()
    return {"rows": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset}


def get_studentship(conn: sqlite3.Connection, studentship_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT s.*, sup.email AS supervisor_email, sup.expertise AS supervisor_expertise,
                  sup.profile_url AS supervisor_profile_url,
                  COALESCE(sh.starred, 0) AS starred, sh.comment
           FROM studentships s
           LEFT JOIN supervisors sup ON sup.id = s.supervisor_id
           LEFT JOIN shortlist sh ON sh.studentship_id = s.id
           WHERE s.id = ?""",
        (studentship_id,),
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["disciplines"] = [
        r["name"]
        for r in conn.execute(
            """SELECT d.name FROM studentship_disciplines sd
               JOIN disciplines d ON d.id = sd.discipline_id
               WHERE sd.studentship_id = ? ORDER BY sd.confidence DESC""",
            (studentship_id,),
        ).fetchall()
    ]
    return d


def list_disciplines(conn: sqlite3.Connection) -> list[str]:
    return [
        r["name"]
        for r in conn.execute(
            """SELECT d.name, COUNT(*) c FROM studentship_disciplines sd
               JOIN disciplines d ON d.id = sd.discipline_id
               GROUP BY d.name HAVING c > 0 ORDER BY d.name"""
        ).fetchall()
    ]
