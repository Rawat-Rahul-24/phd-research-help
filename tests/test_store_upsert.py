"""Tests for the SQLite store upsert/dedupe/expire logic (temp DB, no network)."""
from pathlib import Path

import pytest

from phd_search.core import store
from phd_search.core.models import FundingInfo, Studentship, Supervisor, University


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


def test_expire_source_scoped_only_touches_that_source(db):
    """expire_unseen(source=...) closes only that source's stale rows.

    Regression guard: the source-scoped path once bound ``source`` to the SET
    clause's ``deadline < ?`` placeholder, so ``WHERE source=?`` was bound to a
    date string and matched nothing. Per-source expiry silently closed zero rows.
    """
    store.upsert_studentship(
        db,
        Studentship(
            title="Jobs row",
            university_name="UCL",
            country="England",
            project_url="https://example.org/jobs",
            source="jobs.ac.uk",
            raw={},
        ),
    )
    store.upsert_studentship(
        db,
        Studentship(
            title="Aries row",
            university_name="UCL",
            country="England",
            project_url="https://example.org/aries",
            source="aries",
            raw={},
        ),
    )
    db.execute("UPDATE studentships SET last_seen='2020-01-01T00:00:00'")
    db.commit()

    changed = store.expire_unseen(db, "2099-01-01T00:00:00", "2099-01-01", source="jobs.ac.uk")
    assert changed == 1
    statuses = {
        r["source"]: r["status"]
        for r in db.execute("SELECT source, status FROM studentships").fetchall()
    }
    assert statuses["jobs.ac.uk"] == "closed"
    assert statuses["aries"] == "open"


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


def test_dedupe_hint_creates_distinct_rows(db):
    """Grouped pages share a URL; dedupe_hint keeps each section distinct."""
    base = Studentship(
        title="PhD in Economics",
        university_name="University of Glasgow",
        country="Scotland",
        project_url="https://gla.ac.uk/econ/phd#sec-1",
        source="hei-generic",
        supervisor_name="Prof Smith",
        disciplines=("Economics",),
        dedupe_hint="sec-1",
        raw={},
    )
    section2 = Studentship(
        title="PhD in Economics",
        university_name="University of Glasgow",
        country="Scotland",
        project_url="https://gla.ac.uk/econ/phd#sec-2",
        source="hei-generic",
        supervisor_name="Prof Jones",
        disciplines=("Economics",),
        dedupe_hint="sec-2",
        raw={},
    )
    store.upsert_studentship(db, base)
    store.upsert_studentship(db, section2)
    assert db.execute("SELECT COUNT(*) FROM studentships").fetchone()[0] == 2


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


def test_upsert_funding_info_and_link_by_discipline(db):
    s = Studentship(
        title="Econ PhD",
        university_name="University of Edinburgh",
        country="Scotland",
        project_url="https://example.org/econ",
        source="hei-generic",
        disciplines=("Economics",),
        raw={},
    )
    _, sid = store.upsert_studentship(db, s, disciplines=[("Economics", 0.9)])

    f = FundingInfo(
        title="ESRC Doctoral Scholarship",
        university_name="University of Edinburgh",
        country="Scotland",
        page_url="https://example.org/funding/esrc",
        source="hei-generic",
        funding_body="ESRC",
        description="PhD funding for economics.",
        is_phd_relevant=True,
        eligible_countries=["Home"],
        eligible_disciplines=["Economics", "Geography"],
        eligibility_conditions=["First-class degree"],
        application_deadline="2026-01-31",
        application_url="https://example.org/apply",
        funding_amount="£18000",
        duration="3 years",
        raw={},
    )
    store.upsert_funding_info(db, f)

    links = store.recompute_funding_links(db)
    assert links == 1

    funding = store.get_funding_for_studentship(db, sid)
    assert len(funding) == 1
    assert funding[0]["title"] == "ESRC Doctoral Scholarship"
    assert funding[0]["match_reason"] == "discipline_match"


def test_recompute_funding_links_university_wide_when_no_disciplines(db):
    s = Studentship(
        title="Migration PhD",
        university_name="UCL",
        country="England",
        project_url="https://example.org/mig",
        source="hei-generic",
        disciplines=("Migration Studies",),
        raw={},
    )
    _, sid = store.upsert_studentship(db, s, disciplines=[("Migration Studies", 0.9)])

    f = FundingInfo(
        title="UCL PhD Scholarship",
        university_name="UCL",
        country="England",
        page_url="https://example.org/funding/ucl",
        source="hei-generic",
        is_phd_relevant=True,
        eligible_disciplines=[],
        raw={},
    )
    store.upsert_funding_info(db, f)

    links = store.recompute_funding_links(db)
    assert links == 1

    funding = store.get_funding_for_studentship(db, sid)
    assert funding[0]["match_reason"] == "university_wide"


def test_recompute_funding_links_skips_non_phd_relevant(db):
    s = Studentship(
        title="Econ PhD",
        university_name="UCL",
        country="England",
        project_url="https://example.org/econ",
        source="hei-generic",
        disciplines=("Economics",),
        raw={},
    )
    _, sid = store.upsert_studentship(db, s, disciplines=[("Economics", 0.9)])

    f = FundingInfo(
        title="Masters taught scholarship",
        university_name="UCL",
        country="England",
        page_url="https://example.org/funding/masters",
        source="hei-generic",
        is_phd_relevant=False,
        eligible_disciplines=["Economics"],
        raw={},
    )
    store.upsert_funding_info(db, f)

    links = store.recompute_funding_links(db)
    assert links == 0
    assert store.get_funding_for_studentship(db, sid) == []


def test_get_funding_info_returns_parsed_json_fields(db):
    f = FundingInfo(
        title="Test Scholarship",
        university_name="UCL",
        country="England",
        page_url="https://example.org/funding/test",
        source="hei-generic",
        is_phd_relevant=True,
        eligible_countries=["Home", "Overseas"],
        eligible_disciplines=["Economics"],
        eligibility_conditions=["Merit"],
        raw={},
    )
    _, fid = store.upsert_funding_info(db, f)
    row = store.get_funding_info(db, fid)
    assert row is not None
    assert row["eligible_countries"] == ["Home", "Overseas"]
    assert row["eligible_disciplines"] == ["Economics"]
    assert row["eligibility_conditions"] == ["Merit"]