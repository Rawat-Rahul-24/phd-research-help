"""Merge HESA + OfS + mission groups + universities_seed.yaml into the universities table."""
from __future__ import annotations

from ..config import enabled_countries
from ..config import mission_groups as mg_cfg
from ..config import universities_seed as uni_seed_cfg
from ..core import store
from ..core.models import University
from . import hesa_loader

# Reverse mission-group lookup: university name -> group.
_MISSION_LOOKUP: dict[str, str] | None = None


def _mission_lookup() -> dict[str, str]:
    global _MISSION_LOOKUP
    if _MISSION_LOOKUP is None:
        out: dict[str, str] = {}
        cfg = mg_cfg()
        out["Russell Group"] = list(cfg.get("russell_group", []))
        out["MillionPlus"] = list(cfg.get("million_plus", []))
        out["University Alliance"] = list(cfg.get("university_alliance", []))
        out["GuildHE"] = list(cfg.get("guild_he", []))
        lookup: dict[str, str] = {}
        for group, names in out.items():
            for n in names:
                lookup[n] = group
        _MISSION_LOOKUP = lookup
    return _MISSION_LOOKUP


def _name_aliases_for(name: str) -> list[str]:
    """Common alias forms to aid fuzzy matching."""
    aliases = []
    if "University of " in name:
        aliases.append(name.replace("University of ", ""))
    if ", " in name:
        aliases.append(name.split(",")[0])
    return aliases


def load_all() -> int:
    """Load universities from HESA, enrich with mission groups and seed config. Returns count."""
    from .ofs_loader import enrich as ofs_enrich

    unis = hesa_loader.load()
    lookup = _mission_lookup()

    # Build a dict keyed by normalized name to dedupe and merge.
    by_name: dict[str, University] = {}
    for u in unis:
        by_name[u.name] = u

    # Mission-group enrichment; also drop countries not in the configured list.
    allowed = set(enabled_countries())
    merged: list[University] = []
    for name, u in by_name.items():
        if u.country not in allowed:
            continue
        mg = lookup.get(name)
        if mg:
            u = University(
                instid=u.instid, ukprn=u.ukprn, name=u.name, country=u.country,
                england_region=u.england_region, web_address=u.web_address,
                degree_awarding=u.degree_awarding, mission_group=mg,
                name_aliases=tuple(_name_aliases_for(u.name)), partner_of=u.partner_of,
            )
        else:
            u = University(
                instid=u.instid, ukprn=u.ukprn, name=u.name, country=u.country,
                england_region=u.england_region, web_address=u.web_address,
                degree_awarding=u.degree_awarding, mission_group=None,
                name_aliases=tuple(_name_aliases_for(u.name)), partner_of=u.partner_of,
            )
        merged.append(u)

    # Add any universities from the seed config not already present (e.g. partner institutes).
    allowed = set(enabled_countries())
    existing_names = {u.name for u in merged}
    for entry in uni_seed_cfg().get("universities", []):
        if entry.get("name") in existing_names:
            continue
        country = entry.get("country", "England")
        if country not in allowed:
            continue
        merged.append(
            University(
                instid=str(entry.get("instid")) if entry.get("instid") else None,
                ukprn=None,
                name=entry["name"],
                country=country,
                name_aliases=tuple(_name_aliases_for(entry["name"])),
            )
        )

    conn = store.connect()
    try:
        # Populate disciplines table from classifier config.
        from ..core.classifier import discipline_fields

        store.upsert_disciplines(conn, discipline_fields())

        n = 0
        for u in merged:
            store.upsert_university(conn, u)
            n += 1
        # Enrich with OfS data (web address + degree-awarding) if available.
        ofs_enrich(conn)
        conn.commit()
    finally:
        conn.close()
    return n