"""Controlled browser session.

Playwright owns the browser: it launches Chromium with a temporary profile,
or a shared run profile when one is given, and a fixed viewport, exposes a
local CDP endpoint for the Browser Use agent to attach to, and independently
observes what happens in the browser (navigations, popups, JavaScript
dialogs, console and page errors, failed document requests). It also takes
the screenshots, so evidence does not depend on the AI agent. A temporary
profile is deleted when the session closes. A shared run profile is kept so
later cases can reuse the login.
"""

import asyncio
import logging
import re
import shutil
import socket
import tempfile
from pathlib import Path

from playwright.async_api import BrowserContext, Dialog, Error as PlaywrightError, Page, Playwright, async_playwright

from regression_engine.config import BrowserType, Settings

logger = logging.getLogger(__name__)

MAX_EVENT_TEXT = 300
SCREENSHOT_TIMEOUT_MS = 10_000
SETTLE_TIMEOUT_MS = 3_000
DIALOG_PROBE_TIMEOUT_S = 1.5
POPUP_EVENT = "popup opened by the application"


class BrowserSessionError(RuntimeError):
    pass


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_EVENT_TEXT else text[:MAX_EVENT_TEXT] + "..."


class ControlledBrowserSession:
    def __init__(self, settings: Settings, profile_dir: Path | None = None) -> None:
        if settings.browser != BrowserType.CHROMIUM:
            raise BrowserSessionError(
                f"The AI browser agent drives the browser over the Chrome DevTools Protocol, which requires "
                f"ZTR_BROWSER=chromium (got '{settings.browser.value}')."
            )
        self.settings = settings
        self.cdp_port = _free_port()
        self._playwright: Playwright | None = None
        self.context: BrowserContext | None = None
        self._shared_profile = profile_dir
        self._delete_profile = profile_dir is None
        self._profile_dir: Path | None = None
        self._events: list[str] = []
        self._target_ids: dict[Page, str] = {}
        self._pending: set[asyncio.Future] = set()
        self.open_dialogs: list[Dialog] = []

    @property
    def cdp_url(self) -> str:
        return f"http://127.0.0.1:{self.cdp_port}"

    async def __aenter__(self) -> "ControlledBrowserSession":
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def start(self) -> None:
        if self._shared_profile is not None:
            self._profile_dir = self._shared_profile
            self._profile_dir.mkdir(parents=True, exist_ok=True)
        else:
            self._profile_dir = Path(tempfile.mkdtemp(prefix="ztr-profile-"))
        self._playwright = await async_playwright().start()
        try:
            self.context = await self._playwright.chromium.launch_persistent_context(
                str(self._profile_dir),
                headless=self.settings.headless,
                channel=self.settings.browser_channel or None,
                viewport={"width": self.settings.viewport_width, "height": self.settings.viewport_height},
                args=[f"--remote-debugging-port={self.cdp_port}", "--no-first-run", "--no-default-browser-check"],
                accept_downloads=True,
            )
        except PlaywrightError as exc:
            await self.close()
            raise BrowserSessionError(
                f"Could not launch the browser: {exc.message.splitlines()[0]}. "
                "Run 'playwright install chromium' if the browser is not installed."
            ) from exc
        self.context.set_default_timeout(self.settings.default_timeout_ms)
        self.context.set_default_navigation_timeout(self.settings.navigation_timeout_ms)
        self.context.on("page", self._watch_page)
        for page in self.context.pages:
            self._watch_page(page, opened_by_app=False)

    async def close(self) -> None:
        for dialog in self.open_dialogs:
            try:
                await dialog.dismiss()
            except PlaywrightError:
                pass
        self.open_dialogs.clear()
        if self.context is not None:
            try:
                await self.context.close()
            except PlaywrightError as exc:
                logger.debug("Closing browser context failed: %s", exc)
            self.context = None
        if self._playwright is not None:
            await self._playwright.stop()
            self._playwright = None
        if self._delete_profile and self._profile_dir is not None:
            shutil.rmtree(self._profile_dir, ignore_errors=True)
        self._profile_dir = None

    # ------------------------------------------------------------------
    # Event observation
    # ------------------------------------------------------------------

    def _watch_page(self, page: Page, opened_by_app: bool = True) -> None:
        if opened_by_app:
            self._pending.add(asyncio.ensure_future(self._classify_new_page(page)))
        page.on("framenavigated", lambda frame: frame == page.main_frame and self._events.append(f"navigated: {frame.url}"))
        page.on("dialog", self._on_dialog)
        page.on("pageerror", lambda error: self._events.append(f"page error: {_short(str(error))}"))
        page.on("console", lambda msg: msg.type == "error" and self._events.append(f"console error: {_short(msg.text)}"))
        page.on("response", self._on_response)
        page.on("close", lambda _: self._events.append(f"tab closed: {page.url}"))

    async def _classify_new_page(self, page: Page) -> None:
        """Tabs the application opened (window.open, target=_blank) have an opener; the agent's own tabs do not."""
        try:
            opener = await page.opener()
        except PlaywrightError:
            opener = None
        if opener is not None:
            self._events.append(f"{POPUP_EVENT}: {page.url}")
        else:
            self._events.append(f"new tab opened outside the application: {page.url}")

    def _on_dialog(self, dialog: Dialog) -> None:
        # A registered listener stops Playwright from auto-dismissing the dialog, so the agent can accept or
        # dismiss it as the step requires.
        self.open_dialogs.append(dialog)
        self._events.append(f"{dialog.type} dialog opened: {_short(dialog.message)}")

    def _on_response(self, response) -> None:
        if response.request.resource_type == "document" and response.status >= 400:
            self._events.append(f"HTTP {response.status} for {response.url}")

    def drain_events(self) -> list[str]:
        self._pending = {task for task in self._pending if not task.done()}
        events, self._events = self._events, []
        return events

    # ------------------------------------------------------------------
    # Pages
    # ------------------------------------------------------------------

    def pages(self) -> list[Page]:
        return [p for p in self.context.pages if not p.is_closed()] if self.context else []

    async def first_page(self) -> Page:
        pages = self.pages()
        return pages[0] if pages else await self.context.new_page()

    async def target_id(self, page: Page) -> str | None:
        if page not in self._target_ids:
            try:
                cdp = await self.context.new_cdp_session(page)
                info = await cdp.send("Target.getTargetInfo")
                await cdp.detach()
                self._target_ids[page] = info["targetInfo"]["targetId"]
            except PlaywrightError:
                return None
        return self._target_ids[page]

    async def active_page(self, agent_target_id: str | None = None) -> Page | None:
        """The tab the agent is working in, else the most recently opened open tab."""
        pages = self.pages()
        if agent_target_id:
            for page in pages:
                if await self.target_id(page) == agent_target_id:
                    return page
        return pages[-1] if pages else None

    async def navigate(self, page: Page, url: str) -> str | None:
        """Navigate and wait for the page to load. Returns an error description, or None on success."""
        try:
            response = await page.goto(url, wait_until="load", timeout=self.settings.navigation_timeout_ms)
        except PlaywrightError as exc:
            return f"Navigation to {url} failed: {exc.message.splitlines()[0]}"
        await self.settle(page)
        await self.dismiss_access_gate(page)
        if response is not None and response.status >= 400:
            return f"Navigation to {url} returned HTTP {response.status}"
        return None

    async def dismiss_access_gate(self, page: Page) -> str | None:
        """Continue past an interstitial that only asks to enter the site. Never a CAPTCHA or a login."""
        if page is None or page.is_closed() or await self.dialog_open():
            return None
        text = (await self.page_text(page) or "").lower()
        if "continue shopping" not in text and "click the button below to continue" not in text:
            return None
        for role in ("button", "link"):
            control = page.get_by_role(role, name=re.compile(r"continue shopping", re.IGNORECASE))
            try:
                if await control.count() and await control.first.is_visible():
                    await control.first.click()
                    await self.settle(page)
                    return "Continue shopping"
            except PlaywrightError:
                continue
        return None

    async def settle(self, page: Page) -> None:
        """Wait for load, then briefly for network idle; slow pages are not an error here."""
        if await self.dialog_open():
            return
        for state, timeout in (("load", self.settings.navigation_timeout_ms), ("networkidle", SETTLE_TIMEOUT_MS)):
            try:
                await page.wait_for_load_state(state, timeout=timeout)
            except PlaywrightError:
                return

    async def page_state(self, page: Page | None) -> tuple[str | None, str | None]:
        if page is None or page.is_closed():
            return None, None
        try:
            return page.url, await asyncio.wait_for(page.title(), timeout=5)
        except (PlaywrightError, asyncio.TimeoutError):
            return page.url, None

    async def page_text(self, page: Page) -> str | None:
        try:
            return await asyncio.wait_for(page.inner_text("body", timeout=5_000), timeout=6)
        except (PlaywrightError, asyncio.TimeoutError):
            return None

    async def screenshot(self, page: Page | None, path: Path, full_page: bool = False) -> str | None:
        """Save a screenshot. Returns an error description, or None on success."""
        if page is None or page.is_closed():
            return "no open page to capture"
        if await self.dialog_open():
            return "screenshot skipped: a JavaScript dialog is open"
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            await page.screenshot(path=str(path), full_page=full_page, timeout=SCREENSHOT_TIMEOUT_MS, animations="disabled")
        except PlaywrightError as exc:
            return f"screenshot failed: {exc.message.splitlines()[0]}"
        return None

    async def dialog_open(self) -> bool:
        """Whether a JavaScript dialog is still blocking a page.

        The agent may close dialogs over CDP, which Playwright is not told about, so this probes: page scripts
        cannot run while a dialog is open.
        """
        still_open = []
        for dialog in self.open_dialogs:
            page = dialog.page
            if page is None or page.is_closed():
                continue
            try:
                await asyncio.wait_for(page.evaluate("1"), timeout=DIALOG_PROBE_TIMEOUT_S)
            except asyncio.TimeoutError:
                still_open.append(dialog)
            except PlaywrightError:
                pass
        self.open_dialogs = still_open
        return bool(still_open)
