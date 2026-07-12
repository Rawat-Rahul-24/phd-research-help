"""Unit tests for the QUB detail-page parser (no network)."""
from __future__ import annotations

from phd_search.sources.university_direct import _parse_qub_detail, _surname_of


def _wrap(body: str) -> str:
    return f"<html><body>{body}</body></html>"


# Real QUB summary markup, flattened to body text by selectolax:
#   "Project Summary Supervisor Dr Nick Birse Research Profile Mode of Study
#    Full-time: 4 Funding Body BBSRC via Samworth Brothers ... Application
#    Deadline 31 August 2026 Start Date 24 April 2026 ..."
SUPERV_EMAIL = (
    '<div>Project Summary Supervisor Dr Nick Birse Research Profile '
    'Mode of Study Full-time: 4 Funding Body BBSRC via Samworth Brothers Funded '
    'Apply now Register your interest</div>'
    '<div>Application Deadline 31 August 2026 Start Date 24 April 2026 '
    'Project details Subject information</div>'
    '<a href="mailto:n.birse@qub.ac.uk">email</a>'
    '<a href="https://pure.qub.ac.uk/en/persons/nick-birse">Research Profile</a>'
)


def test_qub_supervisor_name_has_no_label_suffix():
    s = _parse_qub_detail("AI Enabled Supply Chain", "u", _wrap(SUPERV_EMAIL),
                          "Queen's University Belfast", "Northern Ireland", "QUB")
    assert s.supervisor_name == "Dr Nick Birse"  # not "... Birse Research"
    assert s.supervisor_email == "n.birse@qub.ac.uk"
    assert s.deadline == "2026-08-31"
    # Start date (24 April 2026) must NOT be returned as the deadline.
    assert s.deadline != "2026-04-24"
    assert s.funding_status == "Funded"


def test_qub_deadline_none_specified_is_not_a_start_date():
    body = (
        "Application Deadline None specified Start Date 21 September 2026 "
        "Project details Subject information Course content"
    )
    s = _parse_qub_detail("Children ownership", "u", _wrap(body),
                          "Queen's University Belfast", "Northern Ireland", "QUB")
    assert s.deadline is None  # genuinely no deadline; start date must NOT leak in


def test_qub_deadline_with_ordinal():
    body = "Application Deadline 31st August 2026 Start Date 24 April 2026 Project details"
    s = _parse_qub_detail("X", "u", _wrap(body),
                          "Queen's University Belfast", "Northern Ireland", "QUB")
    assert s.deadline == "2026-08-31"


def test_qub_profile_url_from_research_profile_anchor():
    body = (
        'Supervisor Dr Laura Boyle Research Profile Mode of Study Full-time: 4 '
        '<a href="mailto:laura.boyle@qub.ac.uk">email</a>'
        '<a href="https://pure.qub.ac.uk/en/persons/laura-boyle">Research Profile</a>'
    )
    s = _parse_qub_detail("Data-Driven Decisions", "u", _wrap(body),
                          "Queen's University Belfast", "Northern Ireland", "QUB")
    assert s.supervisor_name == "Dr Laura Boyle"
    assert s.supervisor_email == "laura.boyle@qub.ac.uk"
    assert s.supervisor_profile_url == "https://pure.qub.ac.uk/en/persons/laura-boyle"


def test_qub_profile_url_from_surname_anchor():
    body = (
        'Supervisor Dr Aisling O\'Boyle Mode of Study Full-time '
        '<a href="mailto:a.oboyle@qub.ac.uk">email</a>'
        '<a href="https://pure.qub.ac.uk/en/persons/aisling-oboyle/">O\'Boyle</a>'
    )
    s = _parse_qub_detail("LIFELANGS", "u", _wrap(body),
                          "Queen's University Belfast", "Northern Ireland", "QUB")
    assert s.supervisor_name == "Dr Aisling O'Boyle"
    assert s.supervisor_profile_url == "https://pure.qub.ac.uk/en/persons/aisling-oboyle/"


def test_qub_generic_mailbox_rejected():
    body = (
        'Supervisor Dr Joe Butterfield Mode of Study '
        '<a href="mailto:admissions@qub.ac.uk">admissions</a>'
        '<a href="mailto:j.butterfield@qub.ac.uk">supervisor</a>'
    )
    s = _parse_qub_detail("X", "u", _wrap(body),
                          "Queen's University Belfast", "Northern Ireland", "QUB")
    assert s.supervisor_email == "j.butterfield@qub.ac.uk"


def test_surname_of_strips_titles():
    assert _surname_of("Dr Laura Boyle") == "Boyle"
    assert _surname_of("Professor Aidan Feeney") == "Feeney"
    assert _surname_of("Dr Aisling O'Boyle") == "O'Boyle"
    assert _surname_of(None) is None