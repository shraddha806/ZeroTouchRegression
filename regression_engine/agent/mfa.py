"""Finish a login that stops on a one-time verification code.

The agent must not invent the code. When the application shows a verification
page, the engine asks the operator to type the code in the terminal, enters
it in the browser, and continues only after that page is gone.
"""

from __future__ import annotations

import asyncio
import re
import sys
from dataclasses import dataclass

from playwright.async_api import Error as PlaywrightError, Page

CODE = re.compile(r"^[A-Za-z0-9]{4,10}$")
MAX_ATTEMPTS = 3


@dataclass
class VerificationResult:
    completed: bool
    error: str | None = None


def looks_like_verification(url: str | None, title: str | None, text: str | None) -> bool:
    blob = " ".join(part for part in (url, title, text) if part).lower()
    return (
        "verify your identity" in blob
        or "verification code" in blob
        or "/identity/verification/" in blob
        or "smsverification" in blob
    )


async def verification_required(page: Page | None, session) -> bool:
    if page is None or page.is_closed():
        return False
    url, title = await session.page_state(page)
    text = await session.page_text(page)
    return looks_like_verification(url, title, text)


async def complete_terminal_verification(page: Page, session, read_code=None) -> VerificationResult:
    """Ask for the code in the terminal and submit it on the open verification page."""
    reader = read_code or _read_code
    for attempt in range(1, MAX_ATTEMPTS + 1):
        if not await verification_required(page, session):
            return VerificationResult(True)
        print(
            "\nThe application is waiting for a verification code.\n"
            "Check your phone, then type the code in this terminal and press Enter.\n"
            "The browser will stay on the verification page until the code is accepted.",
            flush=True,
        )
        try:
            code = await asyncio.to_thread(reader, attempt)
        except EOFError:
            return VerificationResult(False, "No verification code was entered in the terminal.")
        if not code:
            print("No code was entered.", flush=True)
            continue
        if not CODE.match(code):
            print("Enter only the verification code, with no spaces.", flush=True)
            continue
        problem = await _submit_code(page, session, code)
        if problem:
            return VerificationResult(False, problem)
        if not await verification_required(page, session):
            print("Verification code accepted.", flush=True)
            return VerificationResult(True)
        print("That code was not accepted. A new code may be required.", flush=True)
    return VerificationResult(False, "The verification code was not accepted.")


def _read_code(attempt: int) -> str:
    if not sys.stdin or not sys.stdin.isatty():
        raise EOFError("terminal input is not available")
    label = "Verification code: " if attempt == 1 else f"Verification code (attempt {attempt}/{MAX_ATTEMPTS}): "
    return input(label).strip()


async def _submit_code(page: Page, session, code: str) -> str | None:
    field = page.get_by_role("textbox", name=re.compile(r"verification code", re.IGNORECASE))
    try:
        if not await field.count():
            field = page.locator("input[type='text'], input[type='tel'], input:not([type])").first
        await field.first.fill(code)
        remember = page.get_by_role("checkbox", name=re.compile(r"don.?t ask again", re.IGNORECASE))
        if await remember.count() and not await remember.first.is_checked():
            await remember.first.check()
        verify = page.get_by_role("button", name=re.compile(r"^verify$", re.IGNORECASE))
        if await verify.count():
            await verify.first.click()
        else:
            await field.first.press("Enter")
        await session.settle(page)
    except PlaywrightError as exc:
        return f"The verification code could not be entered: {exc.message.splitlines()[0]}"
    return None
