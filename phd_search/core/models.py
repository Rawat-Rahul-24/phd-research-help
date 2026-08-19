"""Frozen dataclasses representing scraped entities."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass(frozen=True)
class University:
    instid: str | None
    ukprn: str | None
    name: str
    country: str  # England | Scotland | Northern Ireland
    england_region: str | None = None
    web_address: str | None = None
    degree_awarding: bool | None = None
    mission_group: str | None = None
    name_aliases: tuple[str, ...] = ()
    partner_of: str | None = None  # instid of parent university

    def to_row(self) -> dict[str, Any]:
        d = asdict(self)
        d["name_aliases"] = list(self.name_aliases)
        return d


@dataclass(frozen=True)
class Supervisor:
    name: str
    email: str | None = None
    profile_url: str | None = None
    expertise: str | None = None
    university_name: str | None = None
    source_url: str | None = None

    def to_row(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Studentship:
    """A single funded PhD studentship advert."""

    title: str
    university_name: str
    country: str  # England | Scotland | Northern Ireland
    project_url: str
    source: str  # 'jobs.ac.uk', 'sgsss', 'findaphd', 'uni-direct', ...
    supervisor_name: str | None = None
    supervisor_email: str | None = None
    supervisor_profile_url: str | None = None
    supervisor_expertise: str | None = None
    apply_url: str | None = None
    funding_status: str | None = None
    funding_source: str | None = None
    funding_amount: str | None = None
    funding_amount_gbp: float | None = None
    deadline: str | None = None  # ISO date
    disciplines: tuple[str, ...] = ()
    dedupe_hint: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def to_row(self) -> dict[str, Any]:
        d = asdict(self)
        d["disciplines"] = list(self.disciplines)
        return d


@dataclass(frozen=True)
class FundingInfo:
    """A PhD/doctoral funding body, scholarship, or eligibility page."""

    title: str
    university_name: str
    country: str
    page_url: str
    source: str
    funding_body: str | None = None
    description: str | None = None
    is_phd_relevant: bool = True
    eligible_countries: tuple[str, ...] = ()
    eligible_disciplines: tuple[str, ...] = ()
    eligibility_conditions: tuple[str, ...] = ()
    application_deadline: str | None = None
    application_url: str | None = None
    funding_amount: str | None = None
    duration: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def to_row(self) -> dict[str, Any]:
        d = asdict(self)
        d["eligible_countries"] = list(self.eligible_countries)
        d["eligible_disciplines"] = list(self.eligible_disciplines)
        d["eligibility_conditions"] = list(self.eligibility_conditions)
        return d


@dataclass
class SourceRun:
    """Result summary of one scrape run for a single source."""

    command: str
    source: str
    started_at: str = field(default_factory=_now_iso)
    finished_at: str | None = None
    urls_fetched: int = 0
    studentships_upserted: int = 0
    studentships_new: int = 0
    studentships_closed: int = 0
    errors: int = 0
    error_log: list[dict[str, str]] = field(default_factory=list)

    def to_row(self) -> dict[str, Any]:
        d = asdict(self)
        return d


def parse_date(value: str | None) -> str | None:
    """Best-effort ISO date extraction from a free-form date string."""
    if not value:
        return None
    s = value.strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y", "%d %B %Y", "%B %d, %Y"):
        try:
            return date.fromisoformat(datetime.strptime(s, fmt).date().isoformat())
        except ValueError:
            continue
    return s  # fall back to the raw string if unparseable