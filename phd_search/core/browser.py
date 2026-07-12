"""Playwright-backed HTML fetch for sources behind bot protection.

FindAPhD, QUB and Ulster return 403 to plain httpx (Cloudflare / edge bot filters).
A real headless Chromium gets through most of them. This module is imported lazily
by the sources that need it, so the rest of the CLI still works without Playwright
or its browser binary installed.

Usage::

    async with BrowserSession() as b:
        status, html = await b.fetch("https://www.findaphd.com/...")

Best-effort: any failure (Playwright missing, browser binary missing, navigation
error, Cloudflare challenge) is raised as :class:`BrowserError`; callers catch it and
yield nothing so the run continues.
"""
from __future__ import annotations


class BrowserError(RuntimeError):
    """Raised when a browser fetch cannot complete (missing dep, blocked, timeout)."""


class BrowserSession:
    """A reusable headless Chromium context for a single source run."""

    def __init__(self, *, headless: bool = True, default_timeout_ms: int = 30000):
        self._headless = headless
        self._timeout = default_timeout_ms
        self._pw = None
        self._browser = None
        self._context = None
        self.fetches = 0  # number of successful page fetches (for run_log fidelity)

    async def __aenter__(self) -> BrowserSession:
        try:
            from playwright.async_api import async_playwright
        except ImportError as e:  # pragma: no cover
            raise BrowserError("playwright not installed") from e
        self._pw = await async_playwright().start()
        try:
            self._browser = await self._pw.chromium.launch(headless=self._headless)
        except Exception as e:  # pragma: no cover  (browser binary missing)
            await self._pw.stop()
            raise BrowserError(f"chromium launch failed: {e}") from e
        # A real, common desktop UA + viewport reduces friction with bot filters.
        self._context = await self._browser.new_context(
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 900},
            locale="en-GB",
        )
        return self

    async def fetch(
        self,
        url: str,
        *,
        wait_until: str = "domcontentloaded",
        wait_selector: str | None = None,
        retries: int = 2,
    ) -> tuple[int, str]:
        """Fetch a page, returning (status, html). Raises BrowserError on hard failure."""
        if self._context is None:
            raise BrowserError("session not started")
        page = await self._context.new_page()
        try:
            last_exc: Exception | None = None
            for _ in range(retries + 1):
                try:
                    resp = await page.goto(url, timeout=self._timeout, wait_until=wait_until)
                    if wait_selector:
                        await page.wait_for_selector(wait_selector, timeout=self._timeout)
                    status = resp.status if resp is not None else 0
                    html = await page.content()
                    self.fetches += 1
                    return status, html
                except Exception as e:  # noqa: BLE001
                    last_exc = e
            raise BrowserError(f"navigation failed for {url}: {last_exc}")
        finally:
            await page.close()

    async def __aexit__(self, *exc) -> None:
        if self._context is not None:
            await self._context.close()
        if self._browser is not None:
            await self._browser.close()
        if self._pw is not None:
            await self._pw.stop()