"""Tests for the SQLite store upsert/dedupe/expire logic (temp DB, no network)."""
from pathlib import Path

import pytest

from phd_search.core import store
from phd_search.core.models import Studentship, Supervisor, University


@pytest.fixture()
def db(tmp_path: Path):
    p = tmp_path / "test.db"
    store.init_db(p)
    conn = store.connect(p)
    store.upsert_disciplines(conn, [("Economics", ["economics"]), ("Migration Studies", ["migration"])])
    yield conn
    conn.close()


def test_upsert_studentship_is_new_then_update(db):
    s = Studentship(
        title="Migration and the City",
        university_name="University of Edinburgh",
        country="Scotland",
        project_url="https://example.org/x",
        source="jobs.ac.uk",
        supervisor_name="Prof Smith",
        disciplines=("Migration Studies",),
        raw={},
    )
    is_new, _ = store.upsert_studentship(db, s, disciplines=[("Migration Studies", 0.9)])
    assert is_new is True
    is_new2, _ = store.upsert_studentship(db, s, disciplines=[("Migration Studies", 0.9)])
    assert is_new2 is False  # same dedupe key -> update, not new
    assert db.execute("SELECT COUNT(*) FROM studentships").fetchone()[0] == 1


def test_expire_marks_unseen_rows(db):
    s = Studentship(
        title="Econ project",
        university_name="UCL",
        country="England",
        project_url="https://example.org/y",
        source="jobs.ac.uk",
        supervisor_name=None,
        raw={},
    )
    store.upsert_studentship(db, s)
    # Simulate a run that did NOT re-encounter this row: set last_seen to the past.
    db.execute("UPDATE studentships SET last_seen='2020-01-01T00:00:00' WHERE status='open'")
    db.commit()
    # Row has no deadline -> should become 'closed'.
    changed = store.expire_unseen(db, "2099-01-01T00:00:00", "2099-01-01")
    assert changed == 1
    assert db.execute("SELECT status FROM studentships").fetchone()["status"] == "closed"


def test_expire_flips_passed_deadline_to_expired(db):
    """A row whose deadline has passed becomes 'expired', not 'closed'."""
    s = Studentship(
        title="Past deadline project",
        university_name="UCL",
        country="England",
        project_url="https://example.org/past",
        source="jobs.ac.uk",
        supervisor_name=None,
        deadline="2020-01-01",
        raw={},
    )
    store.upsert_studentship(db, s)
    db.execute("UPDATE studentships SET last_seen='2020-01-01T00:00:00' WHERE status='open'")
    db.commit()
    changed = store.expire_unseen(db, "2099-01-01T00:00:00", "2099-01-01")
    assert changed == 1
    row = db.execute("SELECT status, deadline_passed_at FROM studentships").fetchone()
    assert row["status"] == "expired"
    assert row["deadline_passed_at"] == "2099-01-01"


def test_expire_leaves_recently_seen_rows_open(db):
    """A row re-seen this run (last_seen == run start) stays open."""
    s = Studentship(
        title="Seen this run",
        university_name="UCL",
        country="England",
        project_url="https://example.org/seen",
        source="jobs.ac.uk",
        supervisor_name=None,
        deadline="2020-01-01",  # passed, but re-seen so must NOT expire
        raw={},
    )
    store.upsert_studentship(db, s)
    # last_seen is 'now' from upsert; a run that started before now sees it as re-seen.
    db.commit()
    changed = store.expire_unseen(db, "2000-01-01T00:00:00", "2099-01-01")
    assert changed == 0
    assert db.execute("SELECT status FROM studentships").fetchone()["status"] == "open"


def test_cross_source_dedupe_merges_urls_and_keeps_first_source(db):
    """Two sources, same dedupe_key: one row, URLs merged, first source preserved, gaps filled."""
    import json

    s1 = Studentship(
        title="Green Hydrogen Transitions",
        university_name="University of Edinburgh",
        country="Scotland",
        project_url="https://jobs.ac.uk/job/123",
        source="jobs.ac.uk",
        supervisor_name="Prof Smith",
        deadline="2026-09-01",
        raw={"urls": ["https://jobs.ac.uk/job/123"], "listing_url": "https://jobs.ac.uk/search"},
    )
    s2 = Studentship(
        title="Green Hydrogen Transitions",
        university_name="University of Edinburgh",
        country="Scotland",
        project_url="https://www.sgsss.ac.uk/p/green-hydrogen",
        source="sgsss",
        supervisor_name="Prof Smith",
        funding_source="SGSSS studentship",  # a field the first source lacked
        deadline="2026-09-01",
        raw={"urls": ["https://www.sgsss.ac.uk/p/green-hydrogen"]},
    )
    store.upsert_studentship(db, s1)
    store.upsert_studentship(db, s2)
    assert db.execute("SELECT COUNT(*) FROM studentships").fetchone()[0] == 1
    row = db.execute("SELECT source, funding_source, raw_json FROM studentships").fetchone()
    # First-seen source is preserved (not overwritten by the second source).
    assert row["source"] == "jobs.ac.uk"
    # Gap filled from the richer (second) source (COALESCE keeps existing, fills nulls).
    assert row["funding_source"] == "SGSSS studentship"
    raw = json.loads(row["raw_json"])
    # URLs from both sources are merged.
    assert set(raw["urls"]) == {"https://jobs.ac.uk/job/123", "https://www.sgsss.ac.uk/p/green-hydrogen"}
    # Every contributing source is recorded.
    assert raw["sources"] == ["jobs.ac.uk", "sgsss"]


def test_upsert_university_and_resolve(db):
    u = University(instid="0128", ukprn="1", name="University of Edinburgh", country="Scotland")
    store.upsert_university(db, u)
    uid = store.resolve_university_id(db, "University of Edinburgh")
    assert uid is not None
    # Fuzzy alias match.
    assert store.resolve_university_id(db, "Edinburgh") is not None


def test_upsert_supervisor_merges_email(db):
    sid = store.upsert_supervisor(db, Supervisor(name="Prof Smith", profile_url="https://x"))
    store.upsert_supervisor(db, Supervisor(name="Prof Smith", profile_url="https://x", email="s@x"))
    assert db.execute("SELECT email FROM supervisors WHERE id=?", (sid,)).fetchone()["email"] == "s@x"