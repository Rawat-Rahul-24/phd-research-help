"""Registry of source fetchers by name."""
from __future__ import annotations

from ..config import sources_config
from .base import Source
from .jobsacuk import JobsAcUkSource

# Sources are imported lazily inside get() so optional deps (playwright, pdfplumber)
# don't break the CLI when only the primary source is used.

_REGISTRY: dict[str, str] = {
    "jobs.ac.uk": "JobsAcUkSource",
}


def enabled() -> list[str]:
    """Return configured+enabled sources whose fetcher module is importable."""
    cfg = sources_config().get("sources", {})
    out: list[str] = []
    for name, c in cfg.items():
        if not c.get("enabled", True):
            continue
        try:
            get(name)
        except (KeyError, ImportError):
            continue
        out.append(name)
    return out


def get(name: str) -> type[Source]:
    if name == "jobs.ac.uk":
        return JobsAcUkSource
    # Phase 2-4 sources are registered once implemented.
    if name == "sgsss":
        from .sgsss import SgsssSource
        return SgsssSource
    if name == "aries":
        from .aries import AriesSource
        return AriesSource
    if name == "wrdtp":
        from .wrdtp import WrdtpSource
        return WrdtpSource
    if name == "panorama":
        from .panorama import PanoramaSource
        return PanoramaSource
    if name == "gw4":
        from .gw4 import Gw4Source
        return Gw4Source
    if name == "mgsdtp":
        from .mgsdtp import MgsDtpSource
        return MgsDtpSource
    if name == "findaphd":
        from .findaphd import FindAPhDSource
        return FindAPhDSource
    if name == "uni-direct":
        from .university_direct import UniversityDirectSource
        return UniversityDirectSource
    if name == "hei-generic":
        from .hei_generic import HeiGenericSource
        return HeiGenericSource
    if name == "ukri":
        from .ukri import UkriSource
        return UkriSource
    raise KeyError(f"Unknown source: {name}")