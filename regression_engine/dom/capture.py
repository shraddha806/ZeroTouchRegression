"""DOM capture.

`recorder.js` is injected into every page and frame of the controlled
browser before the application's own scripts run. Whenever the AI agent
interacts with an element (click, typing, change, named keys, form
submission), the recorder describes that element at that moment, before a
navigation can remove it, and reports the description to the engine via a
Playwright binding: role, accessible name, label, placeholder, test ID,
stable attributes, CSS/XPath paths and in-page match counts for each
locator form. It never reads field values.

`DomCapture` buffers those reports, describes elements the agent only
inspected (verification steps), verifies locator candidates against the
live page with Playwright, and takes per-step DOM snapshots (visible
interactive elements plus Playwright's ARIA snapshot, without field values).
"""

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from playwright.async_api import BrowserContext, Error as PlaywrightError, Frame, Page

from regression_engine.dom.sanitize import sanitize_aria_snapshot, sanitize_data
from regression_engine.locators.identifier import to_playwright_locator
from regression_engine.models import DomSnapshot, ElementDescriptor, LocatorCandidate, VerifiedBy
from regression_engine.redaction import Redactor
from regression_engine.utils import utc_now, write_json

logger = logging.getLogger(__name__)

RECORDER_JS = Path(__file__).with_name("recorder.js")
BINDING_NAME = "__ztrRecord"
EVALUATE_TIMEOUT_S = 3.0
ARIA_SNAPSHOT_TIMEOUT_MS = 5_000


@dataclass
class RecordedEvent:
    """One interaction reported by the in-page recorder."""

    payload: dict[str, Any]
    frame: Frame | None

    @property
    def type(self) -> str:
        return self.payload.get("type", "")

    @property
    def ref(self) -> str | None:
        return self.payload.get("ref")


class DomCapture:
    def __init__(self, redactor: Redactor, max_elements: int = 300) -> None:
        self.redactor = redactor
        self.max_elements = max_elements
        self._events: list[RecordedEvent] = []

    async def install(self, context: BrowserContext) -> None:
        """Register the binding and recorder; must run before the application is opened."""
        await context.expose_binding(BINDING_NAME, self._on_record)
        await context.add_init_script(path=str(RECORDER_JS))

    def _on_record(self, source: dict[str, Any], payload: Any) -> None:
        if isinstance(payload, dict):
            self._events.append(RecordedEvent(payload, source.get("frame")))

    def drain(self) -> list[RecordedEvent]:
        events, self._events = self._events, []
        return events

    async def describe_selector(self, page: Page, selector: str) -> RecordedEvent | None:
        """Describe the first element matching a CSS selector, as if it had been interacted with."""
        result = await _evaluate(page.main_frame, "s => window.__ztr ? window.__ztr.describeSelector(s) : null", selector)
        if not isinstance(result, dict) or not result.get("match_count") or "descriptor" not in result:
            return None
        return RecordedEvent({"type": "inspect", **result}, page.main_frame)

    async def is_alive(self, frame: Frame | None, ref: str | None) -> bool:
        if frame is None or ref is None or frame.is_detached():
            return False
        return bool(await _evaluate(frame, "r => !!(window.__ztr && window.__ztr.has(r))", ref))

    async def verify(self, frame: Frame, ref: str, candidates: list[LocatorCandidate]) -> list[LocatorCandidate]:
        """Run each candidate through Playwright on the live page; keep those that resolve to the element."""
        kept = []
        for candidate in candidates:
            try:
                refs = await asyncio.wait_for(
                    to_playwright_locator(frame, candidate).evaluate_all(
                        "els => els.map(e => window.__ztr ? window.__ztr.refOf(e) : null)"
                    ),
                    timeout=EVALUATE_TIMEOUT_S,
                )
            except (PlaywrightError, asyncio.TimeoutError) as exc:
                logger.debug("Locator verification failed for %s: %s", candidate.playwright_python, exc)
                kept.append(candidate)
                continue
            if ref not in refs:
                continue
            candidate.match_count = len(refs)
            candidate.unique = len(refs) == 1
            candidate.verified_by = VerifiedBy.PLAYWRIGHT
            kept.append(candidate)
        return kept

    async def snapshot(self, page: Page, label: str, step_id: str | None, path: Path) -> DomSnapshot | str:
        """Capture and save a DOM snapshot. Returns the snapshot, or a reason why none was taken."""
        inventory = await _evaluate(page.main_frame, "n => window.__ztr ? window.__ztr.inventory(n) : null", self.max_elements)
        if not isinstance(inventory, dict):
            return "DOM snapshot skipped: the page did not respond"
        try:
            aria = await page.locator("body").aria_snapshot(timeout=ARIA_SNAPSHOT_TIMEOUT_MS)
        except PlaywrightError as exc:
            logger.debug("ARIA snapshot failed: %s", exc)
            aria = None
        try:
            title = await asyncio.wait_for(page.title(), timeout=EVALUATE_TIMEOUT_S)
        except (PlaywrightError, asyncio.TimeoutError):
            title = None
        elements = sanitize_data(inventory.get("elements") or [], self.redactor)
        snapshot = DomSnapshot(
            label=label,
            step_id=step_id,
            url=sanitize_data(page.url, self.redactor, "url"),
            title=self.redactor.text(title),
            captured_at=utc_now(),
            interactive_elements=[ElementDescriptor(**e) for e in elements],
            truncated=bool(inventory.get("truncated")),
            aria_snapshot=sanitize_aria_snapshot(aria, self.redactor),
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, snapshot.model_dump(mode="json"))
        return snapshot


async def _evaluate(frame: Frame, expression: str, arg: Any) -> Any:
    try:
        return await asyncio.wait_for(frame.evaluate(expression, arg), timeout=EVALUATE_TIMEOUT_S)
    except (PlaywrightError, asyncio.TimeoutError) as exc:
        logger.debug("DOM evaluation failed: %s", exc)
        return None
