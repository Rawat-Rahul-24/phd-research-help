"""Base class for source fetchers."""
from __future__ import annotations

import abc
from collections.abc import AsyncIterator

from ..core.http_client import HttpClient
from ..core.models import Studentship


class Source(abc.ABC):
    """A source fetcher. Subclasses implement run()."""

    name: str = "base"
    rate_limit: float = 3.0

    def __init__(self, client: HttpClient):
        self.client = client
        # For browser-backed sources that don't use the httpx client; bumped in run().
        self.fetches = 0

    @abc.abstractmethod
    async def run(self) -> AsyncIterator[Studentship]:
        """Yield Studentship records from this source."""
        ...
        yield  # pragma: no cover  (makes the async generator signature explicit)