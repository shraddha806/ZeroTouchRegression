"""Rendering of a generated script.

A script has three parts:

- the header: module docstring and the `SCRIPT` metadata (test case ID,
  version, source run, ...), which change with every version;
- the test: application URL, test data references, one function per plan
  step and the case-level expected results;
- the runtime: identical in every script; runs the steps in order, stops at
  the first failure, takes a screenshot of it and records the page state
  (URL, title, ARIA snapshot, interactive elements; never field values),
  keeps a Playwright trace with ZTR_TRACE=true, collects the browser console output, page errors and
  failed requests per step, and writes JSON results.

Only the test and runtime parts are hashed, so regenerating an identical
script from a newer run does not create a new version.
"""

import hashlib
import pprint
from dataclasses import dataclass

from regression_engine.codegen.common import py
from regression_engine.codegen.steps import StepCode

IMPORTS = '''import argparse
import json
import os
import re
import sys
import time
import traceback
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright
'''

RUNTIME = '''# ---------------------------------------------------------------------------
# Runtime (identical in every generated script)
# ---------------------------------------------------------------------------

PLACEHOLDER = re.compile(r"\\{\\{\\s*([A-Za-z0-9_.\\-]+)\\s*\\}\\}")
MAX_ERROR_CHARS = 2000
MAX_LOG_ENTRIES = 200
MAX_LOG_CHARS = 500


class MissingTestData(RuntimeError):
    pass


def data(key):
    """Test data: the environment variable first, then the plan's value (sensitive data has none)."""
    env_var, default = TEST_DATA[key]
    found = os.environ.get(env_var)
    if found is None:
        found = default
    if found is None:
        raise MissingTestData(f"Set the environment variable {env_var} (sensitive test data '{key}').")
    return found


RUN_STAMP = datetime.now().strftime("%Y%m%d%H%M%S")


def value(template):
    text = PLACEHOLDER.sub(lambda match: data(match.group(1)), template)
    return text.replace("{timestamp}", RUN_STAMP)


def page_text(page):
    try:
        return page.locator("body").inner_text(timeout=3_000)
    except PlaywrightError:
        return ""


def verification_blocked(page):
    blob = f"{page.url} {page.title()} {page_text(page)}".lower()
    return (
        "can't send you a verification code" in blob
        or "cannot send you a verification code" in blob
        or "problem verifying your identity" in blob
    )


def looks_like_verification(page):
    if verification_blocked(page):
        return False
    blob = f"{page.url} {page.title()} {page_text(page)}".lower()
    return (
        "verify your identity" in blob
        or "verification code" in blob
        or "/identity/verification/" in blob
        or "smsverification" in blob
    )


def verification_field(page):
    field = page.get_by_role("textbox", name=re.compile(r"verification code", re.IGNORECASE))
    try:
        if field.count() and field.first.is_visible():
            return field.first
    except PlaywrightError:
        return None
    return None


def login_form_visible(page):
    for selector in ("#username", "#password"):
        field = page.locator(selector)
        try:
            if field.count() and field.first.is_visible():
                return True
        except PlaywrightError:
            continue
    return False


def salesforce_already_logged_in(page):
    """True when this browser profile already has a Salesforce Lightning session."""
    if login_form_visible(page) or looks_like_verification(page) or verification_field(page):
        return False
    return "/lightning/" in (page.url or "").lower()


def salesforce_login_pending(page):
    """True only while Salesforce may still be opening the verification page."""
    url = (page.url or "").lower()
    try:
        title = (page.title() or "").lower()
    except PlaywrightError:
        return False
    if "salesforce.com" not in url and "force.com" not in url:
        return False
    if "/lightning/" in url or login_form_visible(page):
        return False
    return "login" in title or "login" in url or "verification" in url or "identity" in url


def wait_for_verification_page(page):
    """After login, Salesforce can take a moment to open the code page."""
    if verification_blocked(page) or looks_like_verification(page) or verification_field(page):
        return
    if not salesforce_login_pending(page):
        return
    deadline = time.time() + 15
    while time.time() < deadline:
        if verification_blocked(page) or looks_like_verification(page) or verification_field(page):
            return
        if not salesforce_login_pending(page):
            return
        page.wait_for_timeout(250)


def read_verification_code(attempt):
    label = "Verification code: " if attempt == 1 else f"Verification code (attempt {attempt}/3): "
    sys.stdout.write(label)
    sys.stdout.flush()
    try:
        if sys.stdin is not None and sys.stdin.isatty():
            line = sys.stdin.readline()
            if line:
                return line.strip()
    except EOFError:
        pass
    if os.name == "nt" and os.environ.get("ZTR_INTERACTIVE") == "1":
        try:
            console = open("CONIN$", "r", encoding="utf-8", errors="replace")
        except OSError:
            console = None
        if console is not None:
            try:
                line = console.readline()
            finally:
                console.close()
            if line:
                return line.strip()
    raise EOFError("terminal input is not available")


def complete_verification(page):
    """Pause for a one-time verification code when the application asks for one."""
    wait_for_verification_page(page)
    if verification_blocked(page):
        raise AssertionError("Salesforce could not send a verification code right now. Wait and run the script again.")
    if not looks_like_verification(page) and verification_field(page) is None:
        return
    for attempt in range(1, 4):
        if verification_blocked(page):
            raise AssertionError("Salesforce could not send a verification code right now. Wait and run the script again.")
        if not looks_like_verification(page) and verification_field(page) is None:
            return
        field = verification_field(page)
        if field is None:
            try:
                page.get_by_role("textbox", name=re.compile(r"verification code", re.IGNORECASE)).first.wait_for(
                    state="visible", timeout=15_000
                )
            except PlaywrightError:
                pass
            field = verification_field(page)
        if field is None:
            raise AssertionError("Salesforce opened a verification page, but there is no verification code field to fill.")
        print(
            "\\nThe application is waiting for a verification code.\\n"
            "Check your phone, then type the code in this terminal and press Enter.",
            flush=True,
        )
        try:
            code = read_verification_code(attempt)
        except EOFError as exc:
            raise AssertionError("The application asked for a verification code, but no terminal input was available.") from exc
        if not re.fullmatch(r"[A-Za-z0-9]{4,10}", code or ""):
            print("Enter only the verification code, with no spaces.", flush=True)
            continue
        field.fill(code)
        remember = page.get_by_role("checkbox", name=re.compile(r"don.?t ask again", re.IGNORECASE))
        if remember.count() and not remember.first.is_checked():
            remember.first.check()
        verify = page.get_by_role("button", name=re.compile(r"^verify$", re.IGNORECASE))
        if verify.count():
            verify.first.click()
        else:
            field.press("Enter")
        page.wait_for_load_state()
        if not looks_like_verification(page) and verification_field(page) is None:
            print("Verification code accepted.", flush=True)
            return
        print("That code was not accepted. A new code may be required.", flush=True)
    raise AssertionError("The verification code was not accepted.")


def _click_control_label(locator):
    """Click the visible label. Lightning hides the input under a wrapper that ignores clicks."""
    control_id = locator.get_attribute("id")
    label = None
    if control_id:
        label = _last_visible(locator.page.locator(f'label[for="{control_id}"]'))
    if label is not None:
        label.click()
    else:
        locator.click(force=True)


def check_control(locator):
    """Check a box or radio, including a Salesforce Lightning one whose input is hidden."""
    locator.wait_for(state="attached")
    try:
        locator.check(timeout=5_000)
    except PlaywrightError:
        if not locator.is_checked():
            _click_control_label(locator)
    expect(locator).to_be_checked()


def uncheck_control(locator):
    locator.wait_for(state="attached")
    try:
        locator.uncheck(timeout=5_000)
    except PlaywrightError:
        if locator.is_checked():
            _click_control_label(locator)
    expect(locator).not_to_be_checked()


def type_lookup(field, text):
    """Type into a record lookup key by key; some Salesforce lookups only search on key presses."""
    field.click()
    field.fill("")
    field.press_sequentially(text, delay=40)


def _amount_number(text):
    cleaned = re.sub(r"[^0-9.]", "", text or "")
    if cleaned.count(".") > 1:
        cleaned = cleaned.replace(".", "", cleaned.count(".") - 1)
    try:
        return float(cleaned) if cleaned else None
    except ValueError:
        return None


def fill_lightning_amount(field, amount):
    """Replace a Lightning currency value. A second fill can append instead of replacing."""
    wanted = _amount_number(str(amount))
    try:
        current = field.input_value()
    except PlaywrightError:
        current = ""
    if wanted is not None and _amount_number(current) == wanted:
        return
    field.click()
    field.press("Control+A")
    field.fill("")
    field.fill(str(amount))
    try:
        current = field.input_value()
    except PlaywrightError:
        current = ""
    if wanted is not None and _amount_number(current) not in (wanted, None):
        field.click()
        field.press("Control+A")
        field.press("Backspace")
        field.type(str(amount))


def click_named_record_link(page, name):
    """Click a record link when the same name is shown more than once.

    Quote pages show the Opportunity name in the highlight panel and again on
    the Details tab. Both links open the same record, so either visible link
    with that href is the right click. A name that points at two different
    records is still an error.
    """
    details = page.get_by_role("tabpanel", name="Details").get_by_role("link", name=name, exact=True)
    try:
        if details.count() == 1 and details.first.is_visible():
            details.first.click()
            page.wait_for_load_state()
            return
    except PlaywrightError:
        pass
    links = page.get_by_role("link", name=name, exact=True)
    visible = []
    try:
        for index in range(links.count()):
            link = links.nth(index)
            if link.is_visible():
                visible.append(link)
    except PlaywrightError:
        visible = []
    hrefs = set()
    for link in visible:
        try:
            hrefs.add(link.get_attribute("href") or "")
        except PlaywrightError:
            continue
    if visible and len(hrefs) == 1:
        visible[0].click()
        page.wait_for_load_state()
        return
    raise AssertionError(f"The record link {name!r} was not unique.")


def open_saved_quote(page, name):
    """Open the Quote when Save returns to the Opportunity instead of the Quote page."""
    deadline = time.time() + 15
    last_error = None
    while time.time() < deadline:
        url = (page.url or "").lower()
        if "/lightning/r/quote/" in url or re.search(r"/lightning/r/0q0[0-9a-z]{12,15}(?:/|$)", url):
            return
        try:
            click_quote_record(page, name)
            return
        except AssertionError as exc:
            last_error = exc
            page.wait_for_timeout(250)
    raise last_error or AssertionError(f"The Quote record link {name!r} was not found.")


def click_quote_record(page, name):
    """Open the Quote record link, not the same name inside the success toast."""
    pattern = re.compile(rf"^\\s*{re.escape(name)}\\s*$")
    links = page.locator("a[href*='/lightning/r/']").filter(has_text=pattern)
    try:
        count = links.count()
    except PlaywrightError:
        count = 0
    for index in range(count):
        link = links.nth(index)
        try:
            if not link.is_visible():
                continue
            href = (link.get_attribute("href") or "").lower()
        except PlaywrightError:
            continue
        if "/lightning/o/" in href or href.startswith("javascript:"):
            continue
        if "/quote/" in href or re.search(r"/0q0[0-9a-z]{12,15}(?:/|$)", href):
            link.click()
            page.wait_for_load_state()
            return
    raise AssertionError(f"The Quote record link {name!r} was not found.")


def _save_button(page):
    return page.get_by_role("button", name=re.compile(r"^Save$", re.IGNORECASE))


def _wait_for_save_to_close(page, timeout_ms=20000):
    deadline = time.time() + timeout_ms / 1000
    while time.time() < deadline:
        if not _sf_visible(_save_button(page)):
            return True
        page.wait_for_timeout(250)
    return not _sf_visible(_save_button(page))


def click_listbox_option(page, name, wait_ms=None):
    """Click a Lightning combobox option, not a Sales Path tab with the same name.

    Lookup results arrive after the search text is typed, so the option is waited for.
    """
    pattern = re.compile(rf"^\\s*{re.escape(name)}\\s*$")
    items = page.locator("lightning-base-combobox-item").filter(has_text=pattern)
    options = page.locator("[role='option']:not(.slds-path__link):not(.tabHeader)").filter(has_text=pattern)
    deadline = time.time() + (TIMEOUT_MS if wait_ms is None else wait_ms) / 1000
    while True:
        for group in (items, options):
            try:
                option = _last_visible(group)
                if option is not None:
                    option.click()
                    return
            except PlaywrightError:
                continue
        if time.time() >= deadline:
            break
        page.wait_for_timeout(250)
    raise AssertionError(f"The dropdown option {name!r} was not found.")


def select_quote_product(page, name):
    """Select a product in Add Products, either from the lookup or the product grid."""
    try:
        click_listbox_option(page, name, wait_ms=0)
        return
    except AssertionError:
        pass
    product = re.sub(r"\\s+[A-Z]{1,3}\\d+$", "", name or "").strip() or name
    dialog = page.get_by_role("dialog", name=re.compile(r"add products", re.IGNORECASE))
    scope = dialog.last if dialog.count() else page
    box = scope.get_by_role("checkbox", name=re.compile(rf"^Select item {re.escape(product)}$", re.IGNORECASE))
    try:
        if box.count() and box.first.is_visible():
            if not box.first.is_checked():
                check_control(box.first)
            return
    except PlaywrightError:
        pass
    raise AssertionError(f"The product {name!r} was not found in Add Products.")


def click_visible_save(page):
    """Click the visible Save button. Quote line items do not use SaveEdit."""
    buttons = page.get_by_role("button", name=re.compile(r"^Save$", re.IGNORECASE))
    try:
        count = buttons.count()
    except PlaywrightError:
        count = 0
    for index in range(count - 1, -1, -1):
        button = buttons.nth(index)
        try:
            if button.is_visible() and button.is_enabled():
                button.click()
                return
        except PlaywrightError:
            continue
    raise AssertionError("The Save button was not found.")


def _on_opportunity_record(page):
    url = (page.url or "").lower()
    if "/lightning/o/" in url:
        return False
    if "/lightning/r/opportunity/" in url:
        return True
    return bool(re.search(r"/lightning/r/006[0-9a-z]{12,15}(?:/|$)", url))


def _opportunity_href(href):
    href = (href or "").lower()
    if "/lightning/o/" in href:
        return False
    return "/lightning/r/opportunity/" in href or bool(re.search(r"/006[0-9a-z]{12,15}(?:/|$)", href))


def _visible_opportunity_link(scope):
    links = scope.get_by_role("link")
    try:
        count = links.count()
    except PlaywrightError:
        return None
    for index in range(count):
        link = links.nth(index)
        try:
            if not link.is_visible():
                continue
            href = link.get_attribute("href") or link.get_attribute("data-recordid") or ""
            label = (link.inner_text() or "").strip().lower()
        except PlaywrightError:
            continue
        if label in {"opportunity", "opportunities"}:
            continue
        if _opportunity_href(href) or str(href).lower().startswith("006"):
            return link
    return None


def _follow_record_link(t, link):
    page = t.page
    opened = None
    try:
        with page.expect_popup(timeout=2500) as popup:
            link.click()
        opened = popup.value
    except PlaywrightError:
        opened = None
    if opened is not None and not opened.is_closed():
        t.page = opened
        t.page.wait_for_load_state()
        return t.page
    page.wait_for_load_state()
    return page


def open_converted_opportunity(t):
    """Open the Opportunity created by Lead conversion.

    The confirmation dialog link is preferred. Earlier cases in the same browser
    session leave other Opportunity links on the page, so a page-wide record
    locator is not unique. The dialog link can open a new tab.
    """
    page = t.page
    if _on_opportunity_record(page):
        return page
    deadline = time.time() + max(TIMEOUT_MS, 20_000) / 1000
    link = None
    while time.time() < deadline and link is None:
        page = t.page
        named = page.get_by_role("dialog", name=re.compile(r"your lead has been converted", re.IGNORECASE))
        try:
            named_open = named.count() > 0
        except PlaywrightError:
            named_open = False
        if named_open:
            link = _visible_opportunity_link(named.last)
        else:
            dialog = page.get_by_role("dialog")
            try:
                dialog_open = dialog.count() > 0
            except PlaywrightError:
                dialog_open = False
            if dialog_open:
                link = _visible_opportunity_link(dialog.last)
            if link is None and not dialog_open:
                link = _visible_opportunity_link(page.locator("main") if page.locator("main").count() else page)
        if link is None:
            page.wait_for_timeout(250)
    if link is None:
        raise AssertionError("The converted Opportunity link was not found.")
    page = _follow_record_link(t, link)
    deadline = time.time() + max(TIMEOUT_MS, 15_000) / 1000
    while time.time() < deadline and not _on_opportunity_record(page):
        page.wait_for_timeout(200)
        page = t.page
    if not _on_opportunity_record(page):
        raise AssertionError("The Opportunity detail page was not opened.")
    return page


def _sf_visible(locator):
    try:
        return locator.count() and locator.first.is_visible()
    except PlaywrightError:
        return False


def _sf_click(locator):
    try:
        count = locator.count()
        for index in range(count - 1, -1, -1):
            item = locator.nth(index)
            if item.is_visible():
                item.click()
                return True
    except PlaywrightError:
        return False
    return False


def _sf_page_text(page):
    try:
        return page.inner_text("body")
    except PlaywrightError:
        return ""


def _is_quantity(text, quantity):
    """True when the text shows this quantity (25 or 25.00), not a price, date, or longer number."""
    return bool(re.search(rf"(?<![\\d.,$:/-]){re.escape(quantity)}(?:\\.0+)?(?![\\d,:/]|\\.\\d)", text or ""))


def _quantity_input(page):
    """The open Quantity editor. The grid also has a hidden column header labelled Quantity."""
    for role in ("textbox", "spinbutton"):
        fields = page.get_by_role(role, name=re.compile(r"^\\W*Quantity\\W*$", re.IGNORECASE))
        for index in range(fields.count()):
            if fields.nth(index).is_visible():
                return fields.nth(index)
    return None


def _quantity_shown(page, quantity):
    field = _quantity_input(page)
    if field is not None:
        return _is_quantity(field.input_value(), quantity)
    cells = page.get_by_role("gridcell", name=re.compile(r"Edit Quantity", re.IGNORECASE))
    texts = [cells.nth(i).inner_text() for i in range(cells.count()) if cells.nth(i).is_visible()]
    if texts:
        return any(_is_quantity(text, quantity) for text in texts)
    return _is_quantity(_sf_page_text(page), quantity)


def set_quantity(page, quantity, required):
    """Commit the quantity in the line-item grid and check the grid shows it."""
    field = _quantity_input(page)
    if field is None and not _quantity_shown(page, quantity):
        if _sf_click(page.get_by_role("button", name=re.compile(r"^Edit Quantity", re.IGNORECASE))):
            page.wait_for_timeout(250)
            field = _quantity_input(page)
    if field is not None:
        if not _is_quantity(field.input_value(), quantity):
            field.fill(quantity)
        field.press("Tab")
    if field is None and not required:
        return
    deadline = time.time() + 5
    while not _quantity_shown(page, quantity):
        if time.time() >= deadline:
            raise AssertionError(f"The Quantity field does not show {quantity}.")
        page.wait_for_timeout(250)


UPLOAD_ACTION = re.compile(r"^\\s*(?:\\d+[.)]\\s*)?(?:upload|attach)\\b|\\b(?:and|then)\\s+(?:upload|attach)\\b", re.IGNORECASE | re.MULTILINE)
UPLOAD_REFUSED = re.compile(r"(?:can['\\u2019]t|cannot|unable to|failed to) (?:upload|add) [^\\n]*", re.IGNORECASE)
UPLOAD_COUNT = re.compile(r"\\b([1-9]\\d*) of \\1 files? uploaded", re.IGNORECASE)


def _until(page, check, seconds):
    deadline = time.time() + seconds
    while True:
        if check():
            return True
        if time.time() >= deadline:
            return False
        page.wait_for_timeout(250)


def _last_visible(locator):
    try:
        for index in range(locator.count() - 1, -1, -1):
            if locator.nth(index).is_visible():
                return locator.nth(index)
    except PlaywrightError:
        return None
    return None


def _open_record_tab(page, name):
    tab = _last_visible(page.get_by_role("tab", name=name, exact=True))
    if tab is not None and tab.get_attribute("aria-selected") != "true":
        tab.click()


def _line_item_count(page):
    heading = _last_visible(page.get_by_role("heading", name=re.compile(r"^Quote Line Items \\(\\d+\\+?\\)")))
    try:
        found = re.search(r"\\((\\d+)", heading.inner_text()) if heading is not None else None
    except PlaywrightError:
        return None
    return int(found.group(1)) if found else None


def delete_quote_line_item(page, product):
    """Delete the product's line item. The Quote page has its own Delete button, so only the line item dialog is confirmed."""
    actions = page.get_by_role("button", name="Show Actions", exact=True)
    rows = page.get_by_role("row").filter(has_text=product).filter(has=actions)
    _open_record_tab(page, "Related")
    if not _until(page, lambda: _last_visible(rows) is not None and _line_item_count(page), 15):
        raise AssertionError(f"The Quote Line Item {product!r} is not listed on the Quote.")
    before = _line_item_count(page)
    _last_visible(rows).get_by_role("button", name="Show Actions", exact=True).click()
    option = page.get_by_role("menuitem", name="Delete", exact=True)
    if not _until(page, lambda: _last_visible(option) is not None, 10):
        raise AssertionError("The line item menu did not show Delete.")
    _last_visible(option).click()
    dialog = page.get_by_role("dialog").filter(has_text=re.compile(r"delete this quote line item", re.IGNORECASE))
    if not _until(page, lambda: _last_visible(dialog) is not None, 15):
        raise AssertionError("The Delete Quote Line Item confirmation did not open.")
    _last_visible(dialog).get_by_role("button", name="Delete", exact=True).click()
    if not _until(page, lambda: _last_visible(dialog) is None and _line_item_count(page) == before - 1, 30):
        raise AssertionError(f"The Quote Line Item {product!r} was not deleted.")


def expect_no_line_items(page):
    _open_record_tab(page, "Related")
    if not _until(page, lambda: _line_item_count(page) == 0, 15):
        raise AssertionError(f"The Quote still lists {_line_item_count(page)} line item(s).")


def expect_zero_quote_total(page):
    _open_record_tab(page, "Details")
    total = re.compile(r"^\\s*Grand Total\\s*[^\\d\\s-]{0,4}\\s*0[.,]00(?!\\d)")

    def shown():
        fields = page.get_by_role("listitem").filter(has_text="Grand Total")
        try:
            return any(fields.nth(i).is_visible() and total.search(fields.nth(i).inner_text()) for i in range(fields.count()))
        except PlaywrightError:
            return False

    if not _until(page, shown, 30):
        raise AssertionError("The Quote Grand Total is not zero after its only line item was deleted.")


def _attachment_link(page, filename):
    """The file in the open record's list. Salesforce shows `name` without its extension."""
    stem, _, extension = filename.rpartition(".")
    listed = re.compile(rf"^\\s*{re.escape(stem)}(?:\\.{re.escape(extension)})?(?![\\w-])", re.IGNORECASE)
    links = page.locator("a[href*='/ContentDocument/'], a[href*='/lightning/r/069']")
    try:
        for index in range(links.count()):
            link = links.nth(index)
            if link.is_visible() and listed.search(link.inner_text()):
                return link
    except PlaywrightError:
        return None
    return None


def expect_attachment(page, filename="test_proposal.pdf"):
    if not _until(page, lambda: _attachment_link(page, filename) is not None, 15):
        raise AssertionError(f"{filename} is not listed on the record.")


def open_attachment(page, filename="test_proposal.pdf"):
    expect_attachment(page, filename)
    _attachment_link(page, filename).click()
    page.wait_for_load_state()


def _record_file_input(page):
    """The file input of the open record, not one on a hidden earlier page such as the Lead."""
    fields = page.locator("input[type='file']")
    other = None
    for index in range(fields.count()):
        field = fields.nth(index)
        rank = field.evaluate(
            """el => {
                const drawn = el.getClientRects().length || (el.parentElement && el.parentElement.getClientRects().length);
                if (!drawn || el.disabled) return 0;
                const card = el.closest("article");
                return card && /attachments|files/i.test(card.innerText) ? 2 : 1;
            }"""
        )
        if rank == 2:
            return field
        if rank == 1 and other is None:
            other = field
    return other


def upload_attachment(page, filename="test_proposal.pdf"):
    """Attach the plan file to the open record once, and check that the record lists it."""
    if _attachment_link(page, filename) is not None:
        return
    path = None
    for start in (Path(__file__).resolve().parent, Path.cwd()):
        for parent in (start, *start.parents):
            candidate = parent / "test_plans" / "fixtures" / filename
            if path is None and candidate.is_file():
                path = candidate
    if path is None:
        raise AssertionError(f"The attachment {filename} was not found in test_plans/fixtures.")
    if not _until(page, lambda: _record_file_input(page) is not None, 10):
        raise AssertionError("The open record has no file upload control.")
    _record_file_input(page).set_input_files(str(path))

    def ended():
        text = _sf_page_text(page)
        return UPLOAD_REFUSED.search(text) or UPLOAD_COUNT.search(text) or _attachment_link(page, filename) is not None

    if not _until(page, ended, 60):
        raise AssertionError(f"The upload of {filename} did not finish.")
    refused = UPLOAD_REFUSED.search(_sf_page_text(page))
    if refused:
        raise AssertionError(f"Salesforce refused the file: {refused.group(0).strip()}")
    _sf_click(page.get_by_role("button", name=re.compile(r"^Done$", re.IGNORECASE)))
    expect_attachment(page, filename)


def _stage_shown(page, stage):
    """True when the saved Stage is this one. The sales path always lists every stage name."""
    wanted = re.compile(rf"\\bStage\\s*:?\\s*{re.escape(stage)}\\b", re.IGNORECASE)
    try:
        fields = page.get_by_role("listitem").filter(has=page.get_by_role("button", name="Edit Stage", exact=True))
        if fields.count():
            return bool(wanted.search(fields.last.inner_text()))
        path = page.get_by_role("listbox", name="Path Options")
        if path.count():
            return path.first.get_by_role("option", name=stage, exact=True, selected=True).count() > 0
    except PlaywrightError:
        return False
    return bool(wanted.search(_sf_page_text(page)))


def _visible_field(page, name):
    """The shown input with this label, not one on a hidden earlier page."""
    fields = page.get_by_label(name)
    try:
        for index in range(fields.count()):
            field = fields.nth(index)
            if field.is_visible() and field.evaluate("el => ['INPUT', 'TEXTAREA'].includes(el.tagName)"):
                return field
    except PlaywrightError:
        return None
    return None


def complete_salesforce_form(page, instruction, expected=""):
    """Finish named Salesforce Lightning fields and Save when the recorded actions left the form open."""
    blob = f"{instruction or ''}\\n{expected or ''}"
    lowered = blob.lower()
    url = (page.url or "").lower()
    try:
        title = (page.title() or "").lower()
    except PlaywrightError:
        title = ""
    text = _sf_page_text(page).lower()
    if not any(token in f"{url} {title} {text}" for token in ("salesforce", "force.com", "lightning")):
        return

    if any(token in text for token in ("want to hear from you", "feedback", "survey")):
        for name in ("Close", "Dismiss", "No thanks", "Not now"):
            if _sf_click(page.get_by_role("button", name=re.compile(rf"^{re.escape(name)}$", re.IGNORECASE))):
                page.wait_for_load_state()
                break

    text = _sf_page_text(page).lower()
    save_requested = bool(re.search(r"\\bclick\\b.{0,40}\\bsave\\b|\\bsave\\b.{0,20}\\bbutton\\b|\\bclick save\\b", lowered))
    if save_requested and _sf_visible(_save_button(page)):
        _wait_for_save_to_close(page, timeout_ms=15000)
        text = _sf_page_text(page).lower()
    opportunity_saved = (
        save_requested
        and "qualification" in lowered
        and _on_opportunity_record(page)
        and not _sf_visible(_save_button(page))
        and _until(page, lambda: _stage_shown(page, "Qualification"), 6)
    )
    if opportunity_saved:
        return

    if re.search(r"click the opportunity link|opportunity link in (?:that|the) dialog", instruction or "", re.IGNORECASE):
        current = (page.url or "").lower()
        if "/lightning/r/opportunity/" not in current and not re.search(r"/006[0-9a-z]{12,15}(?:/|$)", current):
            named = page.get_by_role("dialog", name=re.compile(r"your lead has been converted", re.IGNORECASE))
            scopes = [named.last, page] if named.count() else [page]
            opened = False
            for scope in scopes:
                link = _visible_opportunity_link(scope)
                if link is not None:
                    link.click()
                    page.wait_for_load_state()
                    opened = True
                    break
            current = (page.url or "").lower()
            if "/lightning/r/opportunity/" not in current and not re.search(r"/006[0-9a-z]{12,15}(?:/|$)", current):
                raise AssertionError("The Opportunity detail page was not opened.")

    # The recorded actions already opened New Quote and Add Products. Clicking them again would start a second record.
    price_book = page.get_by_role("combobox", name=re.compile(r"price book", re.IGNORECASE))
    if "price book" in (instruction or "").lower() and _sf_visible(price_book):
        price_book.first.click()
        option = page.get_by_role("option")
        if option.count() > 1:
            option.nth(1).click()
        _sf_click(_save_button(page))
        page.wait_for_load_state()

    opportunity_form = (
        ("opportunity" in url or "opportunity" in title)
        and _sf_visible(page.get_by_role("button", name=re.compile(r"^Save$", re.IGNORECASE)))
        and (
            page.get_by_role("checkbox", name="Budget Confirmed").count()
            or _visible_field(page, "Amount") is not None
            or page.get_by_role("combobox", name=re.compile(r"^Stage$", re.IGNORECASE)).count()
        )
    )
    if ("edit stage" in lowered or (save_requested and "qualification" in lowered)) and not opportunity_form and not opportunity_saved:
        if _sf_click(page.get_by_role("button", name=re.compile(r"edit stage", re.IGNORECASE))):
            page.wait_for_load_state()
            opportunity_form = _sf_visible(_save_button(page))

    if opportunity_form or ("qualification" in lowered and _sf_visible(page.get_by_role("button", name=re.compile(r"^Save$", re.IGNORECASE)))):
        if "qualification" in lowered:
            combo = page.get_by_role("combobox", name=re.compile(r"^Stage$", re.IGNORECASE))
            current_stage = combo.first.evaluate("el => el.tagName === 'SELECT' ? ((el.options[el.selectedIndex] || {}).text || '') : (el.innerText || '')") if combo.count() else ""
            if combo.count() and "Qualification" not in current_stage:
                if combo.first.evaluate("el => el.tagName") == "SELECT":
                    combo.first.select_option(label="Qualification")
                else:
                    combo.first.click()
                    click_listbox_option(page, "Qualification")
        if "type" in lowered and "--none--" in lowered:
            combo = page.get_by_role("combobox", name=re.compile(r"^Type$", re.IGNORECASE))
            current_type = combo.first.evaluate("el => el.tagName === 'SELECT' ? ((el.options[el.selectedIndex] || {}).text || '') : (el.innerText || '')") if combo.count() else ""
            if combo.count() and current_type.strip() in ("", "--None--", "None"):
                if combo.first.evaluate("el => el.tagName") == "SELECT":
                    labels = combo.first.locator("option").all_inner_texts()
                    choice = next((label.strip() for label in labels if label.strip() not in ("", "--None--", "None")), None)
                    if choice:
                        combo.first.select_option(label=choice)
                else:
                    combo.first.click()
                    options = page.locator("lightning-base-combobox-item")
                    if not options.count():
                        options = page.locator("[role='option']:not(.slds-path__link):not(.tabHeader)")
                    for index in range(options.count()):
                        label = (options.nth(index).inner_text() or "").strip()
                        if label and label not in ("--None--", "None"):
                            options.nth(index).click()
                            break
        for name in ("Budget Confirmed", "Discovery Completed", "ROI Analysis Completed"):
            if name.lower() not in lowered:
                continue
            box = page.get_by_role("checkbox", name=name)
            if box.count() and not box.first.is_checked():
                check_control(box.first)
        if "amount" in lowered:
            match = re.search(r"(?:amount[^\\n.]{0,40}?|type\\s+)(\\d{2,7})\\b", instruction or "", re.IGNORECASE)
            if match:
                field = _visible_field(page, "Amount")
                if field is not None:
                    fill_lightning_amount(field, match.group(1))

    quote_name = None
    if "quote_{timestamp}" in (instruction or "").lower():
        quote_name = value("Quote_{timestamp}")
    else:
        quote = re.search(r"\\b((?:Empty)?Quote_\\d+)\\b", instruction or "")
        if quote:
            quote_name = quote.group(1)
    if quote_name:
        field = _visible_field(page, "Quote Name")
        if field is not None and not (field.input_value() or "").strip():
            field.fill(quote_name)
    for line in (instruction or "").splitlines():
        # Only an instruction to enter a quantity, not a check such as "verify the quantity is updated to 35".
        quantity = re.search(r"Quantity[^\\n.]{0,40}?(\\d+)\\b", line, re.IGNORECASE)
        if quantity and re.search(r"\\b(?:enter|set|type|fill)\\b", line, re.IGNORECASE):
            set_quantity(page, quantity.group(1), not save_requested)
            break

    if UPLOAD_ACTION.search(instruction or ""):
        upload_attachment(page)
    elif "test_proposal.pdf" in lowered:
        expect_attachment(page)

    if save_requested:
        if _sf_visible(_save_button(page)):
            _sf_click(_save_button(page))
            page.wait_for_load_state()
            _wait_for_save_to_close(page)
            if re.search(r"we hit a snag|complete this field", _sf_page_text(page), re.IGNORECASE):
                for name in ("Budget Confirmed", "Discovery Completed", "ROI Analysis Completed"):
                    box = page.get_by_role("checkbox", name=name)
                    if box.count() and not box.first.is_checked():
                        check_control(box.first)
                amount = _visible_field(page, "Amount")
                if amount is not None:
                    fill_lightning_amount(amount, "1000")
                _sf_click(_save_button(page))
                page.wait_for_load_state()
                _wait_for_save_to_close(page)

    if save_requested and "qualification" in lowered and "stage" in lowered:
        if _sf_visible(_save_button(page)):
            raise AssertionError("The Opportunity edit form is still open and unsaved.")
        if not _until(page, lambda: _stage_shown(page, "Qualification"), 6):
            raise AssertionError("The Opportunity page does not show Stage Qualification.")
    if save_requested and _sf_visible(_save_button(page)):
        raise AssertionError("The Salesforce form is still open and unsaved.")


def path_pattern(path):
    """Matches any host, so the script can run against another environment (ZTR_APP_URL).

    Salesforce record pages use either `/lightning/r/Lead/<id>/view` or the compact
    `/lightning/r/<id>/view`. A named record path matches both.
    """
    named = re.fullmatch(r"/lightning/r/([A-Za-z][A-Za-z0-9]*)/\\[\\^/\\]\\+(.*)", path or "")
    if named:
        obj, tail = named.groups()
        tail_pattern = re.escape(tail).replace(re.escape("/[^/]+"), "/[^/?#]+")
        body = rf"/lightning/r/(?:{re.escape(obj)}/)?[^/?#]+{tail_pattern}"
        return re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://[^/?#]+" + body + r"(?:[?#].*)?$")
    escaped = re.escape(path).replace(re.escape("/[^/]+"), "/[^/?#]+")
    return re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://[^/?#]+" + escaped + r"(?:[?#].*)?$")


def _plain(text):
    return (text or "").replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')


def response_text(page):
    """Latest chatbot answer when the page marks one; otherwise the visible page text."""
    selectors = (
        "#convo .markdownContainer",
        "div.outputBox",
        "#convo .outputBox",
        "[data-message-author-role='assistant']",
        "[role='log']",
        "main",
        "body",
    )
    deadline = time.monotonic() + 20
    last = ""
    while True:
        for selector in selectors:
            loc = page.locator(selector)
            try:
                if loc.count():
                    text = loc.last.inner_text(timeout=5_000).strip()
                    if len(text) >= 8:
                        if text == last:
                            return text
                        last = text
                        break
            except PlaywrightError:
                continue
        if time.monotonic() >= deadline:
            return last or page.locator("body").inner_text()
        page.wait_for_timeout(500)


def assert_chat_response(page, message, contains=None, lacks=None, prompt=None, needs_source=False):
    text = response_text(page)
    if len(text) < 8:
        raise AssertionError(f"{message}: the response is empty or incomplete.")
    lowered = _plain(text).lower()
    if contains and _plain(contains).lower() not in lowered:
        raise AssertionError(f"{message}: {contains!r} was not in the response.")
    if lacks:
        checked = text.replace(prompt, "") if prompt else text
        if _plain(lacks).lower() in _plain(checked).lower():
            raise AssertionError(f"{message}: {lacks!r} was present in the response.")
    if needs_source and not re.search(
        r"\\b(?:19|20)\\d{2}\\b|\\b(?:source|according to|as of|nasa|iau|published|records?)\\b",
        text,
        re.IGNORECASE,
    ):
        raise AssertionError(f"{message}: no date or source reference was found.")


def assert_numbered_points(page, count, max_words, no_intro, no_conclusion, message):
    text = response_text(page)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    numbered = []
    for index, line in enumerate(lines):
        match = re.match(r"^(?:\\d+[\\.\\)]|[-*•])\\s+(.*)$", line)
        if match:
            numbered.append((index, match.group(1).strip()))
    if len(numbered) != count:
        raise AssertionError(f"{message}: found {len(numbered)} numbered point(s).")
    if max_words is not None:
        for _index, point in numbered:
            words = [word for word in re.split(r"\\s+", point) if word]
            if len(words) > max_words:
                raise AssertionError(f"{message}: a point has {len(words)} words.")
    if no_intro and numbered and numbered[0][0] != 0:
        raise AssertionError(f"{message}: text appears before the first numbered point.")
    if no_conclusion and numbered and numbered[-1][0] != len(lines) - 1:
        raise AssertionError(f"{message}: text appears after the last numbered point.")


def dismiss_access_gate(page):
    """Continue past an interstitial that only asks to enter the site. Never a CAPTCHA or a login."""
    try:
        text = page.inner_text("body", timeout=5_000).lower()
    except PlaywrightError:
        return
    if "continue shopping" not in text and "click the button below to continue" not in text:
        return
    for role in ("button", "link"):
        control = page.get_by_role(role, name=re.compile(r"continue shopping", re.IGNORECASE))
        try:
            if control.count() and control.first.is_visible():
                control.first.click()
                page.wait_for_load_state()
                return
        except PlaywrightError:
            continue


class Runner:
    """Holds the current page and handles JavaScript dialogs and new tabs."""

    def __init__(self, page):
        self.page = page

    def url(self, path):
        return urljoin(APP_URL, path)

    @contextmanager
    def popup(self):
        with self.page.expect_popup() as info:
            yield
        self.page = info.value
        self.page.wait_for_load_state()

    @contextmanager
    def dialog(self, accept, message=None):
        seen = []

        def handle(dialog):
            seen.append(dialog.message)
            if accept:
                dialog.accept()
            else:
                dialog.dismiss()

        self.page.once("dialog", handle)
        yield
        deadline = time.monotonic() + TIMEOUT_MS / 1000
        while not seen and time.monotonic() < deadline:
            self.page.wait_for_timeout(100)
        if not seen:
            raise AssertionError("Expected a JavaScript dialog, but none was shown.")
        if message is not None and message not in seen[0]:
            raise AssertionError(f"Expected the dialog message {message!r}, but it was {seen[0]!r}.")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _error_text(exc):
    text = f"{type(exc).__name__}: {exc}".strip()
    return text if len(text) <= MAX_ERROR_CHARS else text[:MAX_ERROR_CHARS] + "..."


def execute(headless=True, browser_name="chromium", result_file=None, artifacts_dir=None):
    """Run every step in order; stop at the first failure. Returns (and optionally writes) the results."""
    artifacts = Path(artifacts_dir or os.environ.get("ZTR_ARTIFACTS_DIR") or Path("artifacts") / SCRIPT["test_case_id"])
    result = {"script": SCRIPT, "app_url": APP_URL, "browser": browser_name, "headless": headless,
              "status": "passed", "started_at": _now(), "steps": []}
    started = time.monotonic()
    result["steps"] = [{"step_id": s, "description": d, "expected_results": e, "status": "skipped"} for s, d, e, _ in STEPS]
    missing = sorted({env for env, default in TEST_DATA.values() if default is None and env not in os.environ})
    if missing:
        result["status"] = "error"
        result["missing_test_data"] = missing
        result["error"] = "Missing environment variable(s) for sensitive test data: " + ", ".join(missing)
    else:
        try:
            _run_steps(result, headless, browser_name, artifacts)
        except Exception as exc:
            result["status"], result["error"] = "error", _error_text(exc)
    result["finished_at"] = _now()
    result["duration_ms"] = int((time.monotonic() - started) * 1000)
    result_file = result_file or os.environ.get("ZTR_RESULT_FILE")
    if result_file:
        Path(result_file).parent.mkdir(parents=True, exist_ok=True)
        Path(result_file).write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"{SCRIPT['test_case_id']}: {result['status'].upper()} ({result['duration_ms'] / 1000:.1f}s)")
    if result.get("error"):
        print(f"  {result['error']}")
    return result


def _run_steps(result, headless, browser_name, artifacts):
    log = []

    def record(text):
        if len(log) < MAX_LOG_ENTRIES:
            log.append(text if len(text) <= MAX_LOG_CHARS else text[:MAX_LOG_CHARS] + "...")

    trace = os.environ.get("ZTR_TRACE", "").lower() in ("1", "true", "on")
    with sync_playwright() as playwright:
        profile = os.environ.get("ZTR_BROWSER_PROFILE")
        persistent = bool(profile) and browser_name == "chromium"
        if persistent:
            Path(profile).mkdir(parents=True, exist_ok=True)
            context = playwright.chromium.launch_persistent_context(profile, headless=headless, viewport=VIEWPORT)
            browser = context.browser
        else:
            browser = getattr(playwright, browser_name).launch(headless=headless)
            context = browser.new_context(viewport=VIEWPORT)
        try:
            context.set_default_timeout(TIMEOUT_MS)
            context.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
            context.on("console", lambda message: record(f"console.{message.type}: {message.text}"))
            context.on("weberror", lambda error: record(f"page error: {error.error}"))
            context.on("requestfailed", lambda request: record(f"request failed: {request.method} {request.url} ({request.failure})"))
            if trace:
                context.tracing.start(screenshots=True, snapshots=True)
            expect.set_options(timeout=TIMEOUT_MS)
            runner = Runner(context.pages[0] if context.pages else context.new_page())
            for entry, (_, _, _, function) in zip(result["steps"], STEPS):
                mark, step_started = len(log), time.monotonic()
                entry["started_at"] = _now()
                try:
                    function(runner)
                    entry["status"] = "passed"
                except AssertionError as exc:
                    entry["status"], entry["error"] = "failed", _error_text(exc)
                except Exception as exc:
                    entry["status"], entry["error"] = "error", _error_text(exc)
                    if not isinstance(exc, (PlaywrightError, MissingTestData)):
                        entry["traceback"] = traceback.format_exc()
                entry["duration_ms"] = int((time.monotonic() - step_started) * 1000)
                entry["url"] = runner.page.url
                if len(log) > mark:
                    entry["browser_log"] = log[mark:]
                if entry["status"] != "passed":
                    result["status"] = entry["status"]
                    shot = artifacts / f"{entry['step_id']}_failure.png"
                    try:
                        shot.parent.mkdir(parents=True, exist_ok=True)
                        runner.page.screenshot(path=str(shot), full_page=True, timeout=10_000)
                        entry["screenshot"] = str(shot)
                    except PlaywrightError:
                        pass
                    entry["dom"] = _capture_dom(runner.page, artifacts / f"{entry['step_id']}_failure_dom.json")
                _print_step(entry)
                if entry["status"] != "passed":
                    break
            if trace and result["status"] != "passed":
                artifacts.mkdir(parents=True, exist_ok=True)
                context.tracing.stop(path=str(artifacts / "trace.zip"))
                result["trace"] = str(artifacts / "trace.zip")
            elif trace:
                context.tracing.stop()
        finally:
            context.close()
            if browser is not None and not persistent:
                browser.close()


def _capture_dom(page, path):
    """Page state at a failure, for failure analysis. Field values are never read."""
    state = {"url": page.url}
    try:
        state["title"] = page.title()
        state["aria_snapshot"] = page.locator("body").aria_snapshot(timeout=5_000)
        state["elements"] = page.evaluate(DOM_SCRIPT)
    except PlaywrightError as exc:
        state["error"] = _error_text(exc)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return str(path)


DOM_SCRIPT = """() => {
  const names = ["id", "name", "type", "role", "placeholder", "aria-label", "data-testid", "data-test", "data-qa",
                 "href", "title", "alt", "for"];
  const fields = ["input", "textarea", "select"];
  const found = [];
  const query = "a, button, input, select, textarea, label, summary, [role], [data-testid], h1, h2, h3";
  for (const el of document.querySelectorAll(query)) {
    if (found.length >= 300) break;
    if (el.type === "hidden") continue;
    const attributes = {};
    for (const name of names) {
      const value = el.getAttribute(name);
      if (value) attributes[name] = value.slice(0, 200);
    }
    const box = el.getBoundingClientRect();
    const tag = el.tagName.toLowerCase();
    found.push({tag, attributes, text: fields.includes(tag) ? "" : (el.innerText || "").trim().slice(0, 120),
                visible: box.width > 0 && box.height > 0, disabled: el.disabled === true});
  }
  return found;
}"""


def _print_step(entry):
    print(f"  [{entry['status'].upper():7}] {entry['step_id']} {entry['description']} ({entry['duration_ms'] / 1000:.1f}s)")
    if entry.get("error"):
        print("            " + entry["error"].splitlines()[0])


def _summary(result):
    failed = [s for s in result["steps"] if s["status"] not in ("passed", "skipped")]
    return result.get("error") or "; ".join(f"{s['step_id']}: {s.get('error', s['status'])}" for s in failed)


def main(argv=None):
    parser = argparse.ArgumentParser(description=f"{SCRIPT['test_case_id']}: {SCRIPT['test_case_name']}")
    parser.add_argument("--headed", action="store_true", help="Show the browser window.")
    parser.add_argument("--browser", choices=("chromium", "firefox", "webkit"),
                        default=os.environ.get("ZTR_BROWSER") or "chromium")
    parser.add_argument("--result", help="Write JSON results to this file (or set ZTR_RESULT_FILE).")
    parser.add_argument("--artifacts", help="Directory for failure screenshots (or set ZTR_ARTIFACTS_DIR).")
    args = parser.parse_args(argv)
    result = execute(not args.headed, args.browser, args.result, args.artifacts)
    return 0 if result["status"] == "passed" else 1
'''


@dataclass
class ScriptParts:
    header: str
    imports: str
    meta: str
    body: str

    @property
    def body_sha256(self) -> str:
        return hashlib.sha256((self.imports + self.body).encode("utf-8")).hexdigest()

    @property
    def source(self) -> str:
        return f"{self.header}\n{self.imports}\n{self.meta}\n{self.body}"


def _comment(text: str) -> str:
    return " ".join(text.split())


def render_header(lines: list[str]) -> str:
    text = "\n".join(lines).replace('"""', "'''")
    return f'#!/usr/bin/env python3\nr"""{text}\n"""\n'


def render_meta(meta: dict) -> str:
    return "SCRIPT = " + pprint.pformat(meta, sort_dicts=False, width=110) + "\n"


def render_body(
    test_name: str,
    app_url: str,
    test_data: dict[str, tuple[str, str | None]],
    viewport: dict[str, int],
    timeout_ms: int,
    navigation_timeout_ms: int,
    steps: list[StepCode],
    case_level: StepCode | None,
    setup: list[StepCode] | None = None,
) -> str:
    out: list[str] = [
        f'APP_URL = os.environ.get("ZTR_APP_URL") or {py(app_url)}',
        "",
        "# key: (environment variable, value from the plan; None = sensitive, taken from the environment only)",
        "TEST_DATA = {",
        *[f"    {py(key)}: ({py(env)}, {py(default)})," for key, (env, default) in test_data.items()],
        "}",
        f"VIEWPORT = {py(viewport)}",
        f'TIMEOUT_MS = int(os.environ.get("ZTR_TIMEOUT_MS") or {timeout_ms})',
        f'NAVIGATION_TIMEOUT_MS = int(os.environ.get("ZTR_NAVIGATION_TIMEOUT_MS") or {navigation_timeout_ms})',
        "",
        "",
        "# ---------------------------------------------------------------------------",
        "# Test steps (from the approved test plan; actions as observed during the AI execution)",
        "# ---------------------------------------------------------------------------",
        "",
        "def open_application(t):",
        "    # Open the application, as the AI execution did before the first step.",
        "    page = t.page",
        "    page.goto(APP_URL)",
        "    page.wait_for_load_state()",
        "    dismiss_access_gate(page)",
        "    complete_verification(page)",
        "",
    ]
    registry = [("START", "Open the application", [], "open_application")]
    for code in [*(setup or []), *steps, *([case_level] if case_level else [])]:
        function = "expected_results" if code is case_level else f"step_{code.step_id}".lower()
        function = "".join(c if c.isalnum() else "_" for c in function)
        expected = [code.expected] if code.expected and code is not case_level else []
        if code is case_level:
            expected = [e for e in (code.expected or "").split("\n") if e]
        out += ["", f"def {function}(t):", f"    # {code.step_id}: {_comment(code.description)}"]
        out += [f"    # Expected: {_comment(e)}" for e in expected]
        out.append("    page = t.page")
        out.append("    complete_verification(page)")
        if "log in to salesforce" in (code.description or "").lower():
            out.append("    if salesforce_already_logged_in(page):")
            out.append("        return")
        out += [f"    {line}" for line in code.lines] or ["    pass"]
        out.append("    complete_verification(page)")
        out.append(
            f"    complete_salesforce_form(page, {py(code.description)}, {py(code.expected or '')})"
        )
        out.append("")
        registry.append((code.step_id, code.description, expected, function))

    out += ["", "# (step ID, description, expected results as written in the plan, function)", "STEPS = ["]
    for step_id, description, expected, function in registry:
        out.append(f"    ({py(step_id)}, {py(description)}, {py(expected)}, {function}),")
    out += ["]", "", "", RUNTIME, "",
            f"def test_{test_name}():",
            '    """pytest entry point."""',
            '    result = execute(headless=os.environ.get("ZTR_HEADLESS", "true").lower() != "false",',
            '                     browser_name=os.environ.get("ZTR_BROWSER") or "chromium")',
            '    assert result["status"] == "passed", _summary(result)',
            "", "",
            'if __name__ == "__main__":',
            "    sys.exit(main())",
            ""]
    return "\n".join(out)
