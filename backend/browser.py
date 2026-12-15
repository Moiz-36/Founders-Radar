"""The one way this service launches headless Chromium.

Chromium is ~1 GB per launch, and the embedding model is loaded too: two at once ran the 2Gi
Cloud Run instance out of memory, which kills every run and chat stream on it (find.md #4).
So only one Chromium runs per process at a time; others wait their turn. Page renders and
PDFs are seconds long, so the wait is short.
"""

import threading
from collections.abc import Iterator
from contextlib import contextmanager

MAX_CONCURRENT_BROWSERS = 1
_browser_slots = threading.BoundedSemaphore(MAX_CONCURRENT_BROWSERS)


@contextmanager
def chromium() -> Iterator[object]:
    """Yields a launched Chromium browser, closed (and its slot freed) on exit."""
    # Imported lazily: Playwright is heavy and only page rendering and PDFs need it.
    from playwright.sync_api import sync_playwright

    with _browser_slots, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            yield browser
        finally:
            browser.close()
