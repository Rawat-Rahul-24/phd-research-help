"""Load the HESA provider list into University records, filtering out Wales.

HESA publishes the provider constituency as an XLSX. The exact file URL changes by
collection year, so it is configurable in config/settings.yaml under `hesa_xlsx_url`.
If the URL is absent or the download fails, we look for a manually downloaded copy at
data/hesa_providers.xlsx, then fall back to a small built-in list of UK universities
so the tool is usable offline.

The HESA xlsx columns we use: INSTID, UKPRN, "Published Name", Country (codes incl.
SCOT, WALE, NIRE, plus 9 English regions), Category.
"""
from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from ..config import data_dir, enabled_countries, raw_country_map
from ..core.models import University

# Minimal English-region code -> name (kept for reference; not all HESA files use these).
ENGLAND_REGIONS = {
    "EE": "East of England", "EM": "East Midlands", "L": "London", "NE": "North East",
    "NW": "North West", "SE": "South East", "SW": "South West", "WM": "West Midlands",
    "YH": "Yorkshire and the Humber",
}


def _from_xlsx(path: Path) -> Iterable[University]:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    rows = ws.iter_rows(values_only=True)
    header = [str(c or "").strip() for c in next(rows)]
    # Locate columns by name (case-insensitive substring match).
    def col(name: str) -> int | None:
        for i, h in enumerate(header):
            if name.lower() in h.lower():
                return i
        return None

    idx_inst = col("INSTID") or 0
    idx_ukprn = col("UKPRN")
    idx_name = col("Published Name") or col("Name")
    idx_country = col("Country")
    idx_region = col("Region")
    idx_category = col("Category")

    for r in rows:
        if r is None or all(v is None for v in r):
            continue
        country_code = str(r[idx_country] or "").strip() if idx_country is not None else ""
        country = raw_country_map().get(country_code)
        if country is None or country not in enabled_countries():
            continue  # excluded or unknown -> skip
        name = str(r[idx_name] or "").strip() if idx_name is not None else ""
        if not name:
            continue
        england_region = None
        if country == "England" and idx_region is not None:
            england_region = raw_country_map().get(str(r[idx_region] or "").strip()) or None
            # Region codes map to England by default, but are not themselves a region name.
            if england_region == "England":
                england_region = None
        category = str(r[idx_category] or "").strip() if idx_category is not None else ""
        # Only include degree-awarding providers (universities / HE colleges), skip FE colleges.
        if "FE" in category or category == "Further Education College":
            continue
        yield University(
            instid=str(r[idx_inst] or "").strip() or None,
            ukprn=str(r[idx_ukprn] or "").strip() or None if idx_ukprn is not None else None,
            name=name,
            country=country,
            england_region=england_region,
            name_aliases=(),
        )
    wb.close()


def load() -> list[University]:
    """Load HESA providers as University records (Wales excluded).

    Reads a local HESA provider xlsx at data/hesa_providers.xlsx if present
    (download it from HESA and place it there). If absent, falls back to the
    built-in curated list so the tool works offline.
    """
    local = data_dir() / "hesa_providers.xlsx"
    if local.exists():
        try:
            return list(_from_xlsx(local))
        except Exception:
            # Malformed xlsx — fall back to the built-in list.
            pass
    return _fallback_list()


def _fallback_list() -> list[University]:
    """A built-in, curated list of UK universities (England/Scotland/NI only).

    Used when the HESA xlsx is not available locally. Covers the major degree-awarding
    institutions so the tool is usable offline; the full universe comes from HESA.
    """
    england = [
        "Aston University", "University of Bath", "University of Birmingham", "University of Bristol",
        "University of Cambridge", "City, University of London", "Coventry University",
        "Durham University", "University of East Anglia", "University of Exeter",
        "Falmouth University", "Imperial College London", "Keele University", "University of Kent",
        "King's College London", "Lancaster University", "University of Leeds", "Leeds Beckett University",
        "University of Leicester", "University of Liverpool", "Liverpool John Moores University",
        "London School of Economics and Political Science", "Loughborough University",
        "University of Manchester", "Manchester Metropolitan University", "Newcastle University",
        "University of Nottingham", "Nottingham Trent University", "Open University",
        "University of Oxford", "Oxford Brookes University", "Queen Mary University of London",
        "University of Reading", "University of Sheffield", "Sheffield Hallam University",
        "SOAS University of London", "University of Southampton", "University of Surrey",
        "University of Sussex", "University of Warwick", "University of York", "UCL",
        "University of the West of England", "University of Plymouth", "University of Portsmouth",
        "Bournemouth University", "De Montfort University", "University of Hertfordshire",
        "Royal Holloway, University of London", "Goldsmiths, University of London",
        "University of Hull", "University of Bradford", "University of Salford",
        "University of Lincoln", "University of Essex",
    ]
    scotland = [
        "University of Aberdeen", "University of Dundee", "University of Edinburgh",
        "University of Glasgow", "Heriot-Watt University", "University of Stirling",
        "University of Strathclyde", "University of St Andrews", "University of the West of Scotland",
        "Edinburgh Napier University", "Glasgow Caledonian University", "Robert Gordon University",
        "Abertay University", "University of the Highlands and Islands", "Queen Margaret University",
        "Scotland's Rural College (SRUC)",
    ]
    ni = ["Queen's University Belfast", "Ulster University", "Open University in Northern Ireland"]
    out: list[University] = []
    if "England" in enabled_countries():
        for n in england:
            out.append(University(instid=None, ukprn=None, name=n, country="England"))
    if "Scotland" in enabled_countries():
        for n in scotland:
            out.append(University(instid=None, ukprn=None, name=n, country="Scotland"))
    if "Northern Ireland" in enabled_countries():
        for n in ni:
            out.append(University(instid=None, ukprn=None, name=n, country="Northern Ireland"))
    return out