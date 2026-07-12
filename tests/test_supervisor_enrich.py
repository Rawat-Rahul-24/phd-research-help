"""Unit tests for supervisor_enrich extraction helpers (no network)."""
from __future__ import annotations

from selectolax.parser import HTMLParser

from phd_search.core.supervisor_enrich import (
    _clean_email,
    _harvest_emails,
    _harvest_from_html,
    _harvest_names,
    _is_generic_mailbox,
    _looks_like_person_name,
    _match_email_to_name,
    _name_from_email,
    _page_matches_supervisor,
    _surname,
)

# --- surname extraction -------------------------------------------------------

def test_surname_handles_particles_apostrophes_hyphens():
    assert _surname("Professor Cock van Oosterhout") == "Oosterhout"
    assert _surname("Ms Mary O'Brien") == "O'Brien"
    assert _surname("Dr Anne Lloyd-George") == "Lloyd-George"
    assert _surname("Professor Katie Boyle") == "Boyle"
    assert _surname("Dr Yannis Kostas") == "Kostas"
    assert _surname("Dr") is None  # title only
    assert _surname(None) is None


# --- generic mailbox rejection ------------------------------------------------

def test_is_generic_mailbox_catches_shared_addresses():
    assert _is_generic_mailbox("admissions@ed.ac.uk")
    assert _is_generic_mailbox("research.degree.admissions@plymouth.ac.uk")
    assert _is_generic_mailbox("feeassessment@manchester.ac.uk")
    assert _is_generic_mailbox("pgawards@ed.ac.uk")
    assert _is_generic_mailbox("pgr-school@leeds.ac.uk")
    assert _is_generic_mailbox("webteam@hud.ac.uk")
    assert not _is_generic_mailbox("jane.smith@uea.ac.uk")
    assert not _is_generic_mailbox("c.tealdi@hw.ac.uk")


# --- email matching -----------------------------------------------------------

def test_match_email_to_name_prefers_surname_match():
    # 'Tealdi' surname matches c.tealdi. (_match_email_to_name does not itself filter
    # generic mailboxes — that's _harvest_emails' job — so we pass only personal ones.)
    assert _match_email_to_name(["c.tealdi@hw.ac.uk", "b.xu@hw.ac.uk"], "Prof Cristina Tealdi") == "c.tealdi@hw.ac.uk"


def test_match_email_to_name_single_contact_fallback():
    # No name to match, but a single personal contact -> take it.
    assert _match_email_to_name(["jane.smith@uea.ac.uk"], None) == "jane.smith@uea.ac.uk"


def test_match_email_to_name_ambiguous_returns_none():
    # Two emails, no resolvable name -> don't guess.
    assert _match_email_to_name(["c.tealdi@hw.ac.uk", "b.xu@hw.ac.uk"], None) is None


# --- page-name confirmation ---------------------------------------------------

def test_page_matches_supervisor_when_surname_in_heading():
    html = "<html><body><h1>Professor Dorothee Bakker</h1><p>Climate science.</p></body></html>"
    assert _page_matches_supervisor(HTMLParser(html), {}, "Professor Dorothee Bakker")


def test_page_does_not_match_unrelated_page():
    # A stray external link's page (title doesn't contain the supervisor's surname).
    html = "<html><head><title>ERUNI Doctoral Programme</title></head><body><h1>About</h1></body></html>"
    assert not _page_matches_supervisor(HTMLParser(html), {}, "Dr Jane Smith")


# --- harvest from HTML --------------------------------------------------------

ARIES_PAGE = """
<html><body>
<nav><a>Supervisors</a><ul><li><a>Supervisory Charter</a></li><li><a>Become a supervisor</a></li></ul></nav>
<main>
<h3>Supervisors</h3>
<p>Professor Dorothee Bakker, School of Environmental Sciences, University of East Anglia</p>
<p>Professor Kate Hendry, British Antarctic Survey</p>
</main>
</body></html>
"""

JOBS_PAGE = """
<html><body>
<p>The supervisory team for this project area will consist of Prof. Cristina Tealdi and Dr Yannis Kostas.</p>
<p>Contact: <a href="mailto:c.tealdi@hw.ac.uk">c.tealdi@hw.ac.uk</a> or <a href="mailto:admissions@hw.ac.uk">admissions</a>.</p>
</body></html>
"""


def test_harvest_names_from_heading():
    names = _harvest_names(HTMLParser(ARIES_PAGE))
    assert names and names[0].startswith("Professor Dorothee Bakker")


def test_harvest_from_jobs_advert_finds_supervisor_email():
    name, email, profile = _harvest_from_html(JOBS_PAGE, "https://www.jobs.ac.uk/job/X/")
    assert name and "Tealdi" in name
    assert email == "c.tealdi@hw.ac.uk"  # surname match; generic admissions rejected


def test_harvest_emails_filters_generic():
    emails = _harvest_emails(HTMLParser(JOBS_PAGE))
    assert "c.tealdi@hw.ac.uk" in emails
    assert "admissions@hw.ac.uk" not in emails


def test_harvest_aries_page_has_no_email():
    name, email, profile = _harvest_from_html(ARIES_PAGE, "https://aries-dtp.ac.uk/x/")
    assert name and "Bakker" in name
    assert email is None  # ARIES detail pages don't expose a mailto

# --- name repair helpers ------------------------------------------------------

def test_clean_email_strips_trailing_junk():
    assert _clean_email("fabio.scenini@manchester.ac.uk.%20Please") == "fabio.scenini@manchester.ac.uk"
    assert _clean_email("mailto:masoud.babaei@manchester.ac.uk") == "masoud.babaei@manchester.ac.uk"
    assert _clean_email(None) is None
    assert _clean_email("not an email") is None


def test_name_from_email_firstname_lastname():
    assert _name_from_email("masoud.babaei@manchester.ac.uk") == "Masoud Babaei"
    assert _name_from_email("colin.hare@newcastle.ac.uk") == "Colin Hare"
    # single-token local parts are not derivable
    assert _name_from_email("phd@eruni.org") is None
    assert _name_from_email("k.ho@pml.ac.uk") is None  # initials too short


def test_looks_like_person_name():
    assert _looks_like_person_name("Dr Jane Smith")
    assert _looks_like_person_name("Professor Dorothee Bakker")
    assert _looks_like_person_name("Cock van Oosterhout") is False  # lowercase particle first
    assert _looks_like_person_name("here") is False
    assert _looks_like_person_name("https://eruni.org/doctoral") is False
    assert _looks_like_person_name("AstraZeneca") is False
    assert _looks_like_person_name(None) is False
