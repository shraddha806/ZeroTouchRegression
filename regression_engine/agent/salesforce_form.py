"""Finish Salesforce Lightning form work the agent often leaves unsaved.

The browser agent can open an Opportunity, Quote, or Lead form and then stop
before the required Lightning fields and Save. Hidden checkbox inputs, shadow
DOM Amount fields, related-list actions, and the Convert confirmation dialog
are easy to miss. When the current step already names those actions, the
engine completes them with Playwright and passes the step only if the saved
page shows the expected result.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from playwright.async_api import Error as PlaywrightError, Page

CHECKBOXES = (
    "Budget Confirmed",
    "Discovery Completed",
    "ROI Analysis Completed",
)
LEAD_DROPDOWNS = (
    "Budget Confirmed",
    "Preferred Contact Method",
    "Purchase Timeframe",
)
LEAD_ENTRY = re.compile(
    r"\benter\s+\**(First Name|Last Name|Company|Email|Phone)\**:[ \t]*(\S[^\n]*)"
    r"|\bin the \**(First Name|Last Name|Company|Email|Phone)\** field, enter:[ \t]*(\S[^\n]*)",
    re.IGNORECASE,
)
LEAD_URL = re.compile(r"/lightning/r/(?:lead/)?00q[0-9a-z]{12,15}(?:/|$)", re.IGNORECASE)
SAVE_NAME = re.compile(r"^Save$", re.IGNORECASE)
NONE_VALUE = re.compile(r"^(--None--|None|)$", re.IGNORECASE)
QUOTE_URL = re.compile(r"/lightning/r/(?:quote/)?0q0[0-9a-z]{12,15}(?:/|$)", re.IGNORECASE)
QUOTE_NAME = re.compile(r"\b((?:Empty)?Quote_\d+)\b")
AMOUNT = re.compile(r"(?:Amount[^\n.]{0,40}?|type\s+)(\d{2,7})\b", re.IGNORECASE)
QUANTITY_FIELD = re.compile(r"^\W*Quantity\W*$", re.IGNORECASE)
QUANTITY = re.compile(r"Quantity[^\n.]{0,40}?(\d+)\b", re.IGNORECASE)
STAGE = re.compile(r"\b(?:select|to|Stage)\s+\*{0,2}(Qualification|Prospecting|Needs Analysis|Proposal|Negotiation|Closed Won|Closed Lost)\b", re.IGNORECASE)
QUANTITY_ACTION = re.compile(r"\b(?:enter|set|type|fill)\b", re.IGNORECASE)
# An instruction to upload, not a mention of the Upload Files control or of an uploaded file.
UPLOAD_ACTION = re.compile(r"^\s*(?:\d+[.)]\s*)?(?:upload|attach)\b|\b(?:and|then)\s+(?:upload|attach)\b", re.IGNORECASE | re.MULTILINE)
NEW_QUOTE_ACTION = re.compile(r"\bclick\b[^\n]{0,20}\bnew quote\b", re.IGNORECASE)
ADD_PRODUCTS_ACTION = re.compile(r"\bclick\b[^\n]{0,20}\badd products?\b", re.IGNORECASE)
UPLOAD_REFUSED = re.compile(r"(?:can['\u2019]t|cannot|unable to|failed to) (?:upload|add) [^\n]*", re.IGNORECASE)
UPLOAD_COUNT = re.compile(r"\b([1-9]\d*) of \1 files? uploaded", re.IGNORECASE)
UPLOAD_WAIT_S = 60.0
PAGE_WAIT_S = 6.0
ATTACHMENT_NOTE = re.compile(r"^Attachment file path:\s*(.+)$", re.IGNORECASE)
QUOTE_PAGE_WAIT = re.compile(r"\bwait for the quote detail page\b", re.IGNORECASE)
QUOTE_LINK_WAIT_S = 8.0
SNAG = re.compile(r"we hit a snag|review the (?:following )?errors|complete this field", re.IGNORECASE)


@dataclass
class FormAction:
    action: str
    target: str | None = None
    value: str | None = None
    outcome: str | None = None


@dataclass
class FormFinishResult:
    acted: bool = False
    required: bool = False
    completed: bool = False
    proven: bool = False  # the page itself shows the result, so it outranks a failed agent report
    error: str | None = None
    actual: str | None = None
    actions: list[FormAction] = field(default_factory=list)


@dataclass
class StepNeeds:
    text: str
    expected: str
    checkboxes: list[str] = field(default_factory=list)
    lead_dropdowns: list[str] = field(default_factory=list)
    amount: str | None = None
    quantity: str | None = None
    quote_name: str | None = None
    stage: str | None = None
    fill_type_if_none: bool = False
    save: bool = False
    upload: bool = False
    filename: str = "test_proposal.pdf"
    convert_opportunity_link: bool = False
    new_quote: bool = False
    add_products: bool = False
    price_book: bool = False
    open_stage_edit: bool = False
    quote_detail: bool = False

    @property
    def required(self) -> bool:
        return bool(
            self.save
            or self.stage
            or self.upload
            or self.convert_opportunity_link
            or self.new_quote
            or self.add_products
            or self.quantity
            or self.quote_name
            or self.checkboxes
            or self.amount
        )


def parse_step(instruction: str, expected: str | None = None) -> StepNeeds:
    text = instruction or ""
    expected_text = expected or ""
    blob = f"{text}\n{expected_text}"
    lowered = blob.lower()
    needs = StepNeeds(text=text, expected=expected_text)
    needs.checkboxes = [name for name in CHECKBOXES if name.lower() in lowered]
    needs.lead_dropdowns = [
        name for name in LEAD_DROPDOWNS
        if name.lower() in lowered and "dropdown" in lowered
    ]
    amount = AMOUNT.search(text)
    if amount and "amount" in lowered:
        needs.amount = amount.group(1)
    quantity = next((m for m in map(QUANTITY.search, filter(QUANTITY_ACTION.search, text.splitlines())) if m), None)
    if quantity:
        needs.quantity = quantity.group(1)
    quote = QUOTE_NAME.search(text)
    if quote:
        needs.quote_name = quote.group(1)
    stage = STAGE.search(text) or STAGE.search(expected_text)
    if "qualification" in lowered and ("stage" in lowered or "opportunity" in lowered):
        needs.stage = "Qualification"
    elif stage:
        needs.stage = stage.group(1)
    needs.fill_type_if_none = "type" in lowered and "--none--" in lowered
    needs.save = bool(re.search(r"\bclick\b.{0,40}\bsave\b|\bsave\b.{0,20}\bbutton\b|\bclick save\b", lowered))
    needs.upload = bool(UPLOAD_ACTION.search(text))
    instruction_l = text.lower()
    needs.convert_opportunity_link = bool(re.search(
        r"click the opportunity link|opportunity link in (?:that|the) dialog",
        instruction_l,
    ))
    needs.new_quote = bool(NEW_QUOTE_ACTION.search(text))
    needs.add_products = bool(ADD_PRODUCTS_ACTION.search(text))
    needs.price_book = "price book" in instruction_l
    needs.open_stage_edit = "edit stage" in lowered or (needs.stage is not None and needs.save)
    needs.quote_detail = needs.save and "detail page loads" in expected_text.lower() and "quote" in lowered
    return needs


def lead_values(instruction: str | None) -> dict[str, str]:
    """The Lead fields a step enters. A dropdown maps to "" because the plan accepts any real option."""
    text = instruction or ""
    values = {}
    for match in LEAD_ENTRY.finditer(text):
        label, value = (match.group(1), match.group(2)) if match.group(1) else (match.group(3), match.group(4))
        values[label.title()] = value.strip()
    if "Last Name" not in values:
        return {}
    for name in LEAD_DROPDOWNS:
        if re.search(rf"\bopen the \**{re.escape(name)}\** dropdown", text, re.IGNORECASE):
            values[name] = ""
    return values


def attachment_path(notes: list[str] | None) -> str | None:
    for note in notes or []:
        match = ATTACHMENT_NOTE.match(note.strip())
        if match:
            path = Path(match.group(1).strip())
            if path.is_file():
                return str(path)
    return None


def looks_like_salesforce(url: str | None, title: str | None, text: str | None) -> bool:
    blob = " ".join(part for part in (url, title, text) if part).lower()
    return any(token in blob for token in ("salesforce", "force.com", "lightning"))


async def finish_salesforce_step(
    page: Page | None,
    session,
    instruction,
    notes: list[str] | None = None,
    agent_passed: bool = False,
    lead: dict[str, str] | None = None,
) -> FormFinishResult:
    """Complete named Salesforce actions still open after the agent step.

    A form is only opened when the agent did not finish the step. Repeating
    an opening action after a finished step would create a second record.
    `lead` holds the Lead fields entered so far (see `lead_values`).
    """
    result = FormFinishResult()
    if page is None or page.is_closed():
        return result
    url, title = await session.page_state(page)
    text = await session.page_text(page)
    if not looks_like_salesforce(url, title, text):
        return result

    needs = parse_step(instruction.instruction, instruction.expected_result)
    needs.filename = Path(attachment_path(notes) or needs.filename).name
    result.required = needs.required
    await _dismiss_overlay(page, session, result)
    if needs.convert_opportunity_link:
        await _open_opportunity_record(page, session, result)
    # A step that also saves needs values the engine does not know, so it is not started here.
    if needs.new_quote and not needs.save and not agent_passed:
        await _open_new_quote(page, session, result)
    if needs.price_book:
        await _choose_price_book(page, session, result)
    if needs.add_products and not needs.save and not agent_passed:
        await _open_add_products(page, session, result)
    if needs.open_stage_edit and not await _opportunity_edit_open(page) and not await _opportunity_saved(page, session, needs):
        await _open_stage_edit(page, session, result)
    if await _opportunity_edit_open(page):
        await _complete_opportunity_form(page, session, needs, result)
    if needs.lead_dropdowns:
        await _complete_lead_dropdowns(page, session, needs, result)
    if needs.quote_name:
        await _fill_named_field(page, session, result, "Quote Name", needs.quote_name)
    if needs.quantity:
        await _set_quantity(page, session, result, needs.quantity)
    if needs.upload:
        await _upload_file(page, session, result, attachment_path(notes))
    if needs.price_book:
        await _choose_price_book(page, session, result)
    if needs.save:
        await _save_if_open(page, session, needs, result)
        if await _snag_visible(page, session):
            await _complete_opportunity_form(page, session, needs, result)
            await _complete_lead_dropdowns(page, session, needs, result)
            await _save_if_open(page, session, needs, result)
        if needs.quote_detail:
            await _open_quote_detail(page, session, needs, result)

    upload_error = result.error
    result.completed, result.actual, result.error = await _observe(page, session, needs)
    if not result.completed and upload_error:
        result.error = upload_error
    if result.completed and not agent_passed:
        result.proven = await _proven(page, session, needs, result, lead)
    if result.actions:
        result.acted = True
    elif result.required and result.completed:
        result.acted = True
    return result


async def _open_quote_detail(page: Page, session, needs: StepNeeds, result: FormFinishResult) -> None:
    """Saving a Quote from the Opportunity returns to the Opportunity, so open the saved Quote."""
    deadline = time.monotonic() + QUOTE_LINK_WAIT_S
    while await _on_opportunity_page(page):
        found = await _quote_record_link(page, needs.quote_name)
        if found is not None:
            link, label = found
            try:
                await link.click()
                await page.wait_for_url(QUOTE_URL)
                await session.settle(page)
                result.actions.append(FormAction(
                    "click",
                    f"{label} link in the Opportunity Quotes related list",
                    outcome="Opened the Quote record.",
                ))
            except PlaywrightError:
                return
            return
        if time.monotonic() >= deadline:
            return
        await page.wait_for_timeout(250)


async def open_awaited_quote(page: Page | None, session, instruction: str, quote_name: str | None) -> FormAction | None:
    """Open the saved Quote when a step waits for its page but Salesforce stayed on the Opportunity.

    Saving a Quote from the Opportunity's related list does not navigate to it.
    This only opens the record; the agent still verifies what the page shows.
    """
    if page is None or page.is_closed() or not QUOTE_PAGE_WAIT.search(instruction or ""):
        return None
    deadline = time.monotonic() + QUOTE_LINK_WAIT_S
    while await _on_opportunity_page(page):
        found = await _quote_record_link(page, quote_name)
        if found is not None:
            link, label = found
            try:
                await link.click()
                await page.wait_for_url(QUOTE_URL)
            except PlaywrightError:
                return None
            await session.settle(page)
            return FormAction("click", f"{label} link in the Opportunity Quotes related list", outcome="Opened the Quote record.")
        if time.monotonic() >= deadline:
            return None
        await page.wait_for_timeout(250)
    return None


async def _quote_record_link(page: Page, quote_name: str | None):
    """The visible link to the named Quote, or to the only Quote on the page when no name is known."""
    links = page.locator("a[href*='/lightning/r/']")
    found = {}
    try:
        for index in range(await links.count()):
            link = links.nth(index)
            href = (await link.get_attribute("href") or "").lower()
            if not QUOTE_URL.search(href) or not await link.is_visible():
                continue
            label = (await link.inner_text()).strip()
            if label and (quote_name is None or label == quote_name):
                found.setdefault(href, (link, label))
    except PlaywrightError:
        return None
    return next(iter(found.values())) if len(found) == 1 else None


async def _dismiss_overlay(page: Page, session, result: FormFinishResult) -> None:
    text = (await session.page_text(page) or "").lower()
    if not any(token in text for token in ("want to hear from you", "feedback", "survey")):
        return
    for name in ("Close", "Dismiss", "No thanks", "Not now"):
        button = page.get_by_role("button", name=re.compile(rf"^{re.escape(name)}$", re.IGNORECASE))
        if await _click_visible(button):
            await session.settle(page)
            result.actions.append(FormAction("click", name, outcome="Closed an unrelated Salesforce overlay."))
            return


async def _open_opportunity_record(page: Page, session, result: FormFinishResult) -> None:
    if await _on_opportunity_page(page):
        return
    dialog = page.get_by_role("dialog")
    scopes = []
    if await dialog.count():
        scopes.append(dialog.first)
    scopes.append(page)
    for scope in scopes:
        label = await _click_opportunity_link(scope)
        if label:
            await session.settle(page)
            result.actions.append(FormAction("click", label, outcome="Opened the Opportunity record."))
            return


async def _click_opportunity_link(scope) -> str | None:
    links = scope.get_by_role("link")
    try:
        count = await links.count()
    except PlaywrightError:
        return None
    fallback = None
    for index in range(count):
        link = links.nth(index)
        try:
            if not await link.is_visible():
                continue
            label = (await link.inner_text()).strip()
            href = (await link.get_attribute("href") or "").lower()
        except PlaywrightError:
            continue
        if not label or label.lower() in {
            "account", "contact", "opportunity", "opportunities", "lead", "leads", "home", "quotes",
        }:
            continue
        if "/lightning/o/" in href:
            continue
        if _opportunity_href(href):
            try:
                await link.click()
                return label
            except PlaywrightError:
                continue
        if fallback is None and not _other_record_href(href) and "user" not in href:
            fallback = (link, label)
    if fallback is not None and await scope.get_by_text(re.compile(r"^Opportunity$", re.IGNORECASE)).count():
        link, label = fallback
        try:
            await link.click()
            return label
        except PlaywrightError:
            return None
    return None


def _opportunity_href(href: str) -> bool:
    return "/lightning/r/opportunity/" in href or bool(re.search(r"/006[0-9a-z]{12,15}(?:/|$)", href))


def _other_record_href(href: str) -> bool:
    return any(token in href for token in ("/user/", "/account/", "/contact/", "/lead/", "/quote/", "/005", "/001", "/003", "/00q"))


async def _on_opportunity_page(page: Page) -> bool:
    url = (page.url or "").lower()
    try:
        title = (await page.title() or "").lower()
    except PlaywrightError:
        title = ""
    if "/lightning/o/opportunity/" in url:
        return False
    return (
        "/lightning/r/opportunity/" in url
        or bool(re.search(r"/006[0-9a-z]{12,15}(?:/|$)", url))
        or "| opportunity |" in title
    )


async def _open_new_quote(page: Page, session, result: FormFinishResult) -> None:
    if await _visible_field(page, "Quote Name") is not None:
        return
    if await _visible(page.get_by_role("button", name=re.compile(r"new quote", re.IGNORECASE))):
        if await _click_visible(page.get_by_role("button", name=re.compile(r"new quote", re.IGNORECASE))):
            await session.settle(page)
            result.actions.append(FormAction("click", "New Quote", outcome="Opened the Quote form."))
        return
    show = page.get_by_role("button", name=re.compile(r"show actions for quotes", re.IGNORECASE))
    if await _click_visible(show):
        await session.settle(page)
        result.actions.append(FormAction("click", "Show actions for Quotes"))
        new_item = page.get_by_role("menuitem", name=re.compile(r"new quote|^new$", re.IGNORECASE))
        if await _click_visible(new_item) or await _click_visible(
            page.get_by_role("button", name=re.compile(r"new quote", re.IGNORECASE))
        ):
            await session.settle(page)
            result.actions.append(FormAction("click", "New Quote", outcome="Opened the Quote form."))


async def _open_add_products(page: Page, session, result: FormFinishResult) -> None:
    if await _visible(page.get_by_placeholder("Search Products...")):
        return
    add = page.get_by_role("button", name=re.compile(r"add products?", re.IGNORECASE))
    if await _click_visible(add):
        await session.settle(page)
        result.actions.append(FormAction("click", "Add Products"))
        return
    show = page.get_by_role("button", name=re.compile(r"show actions for (quote line items|products)", re.IGNORECASE))
    if await _click_visible(show):
        await session.settle(page)
        result.actions.append(FormAction("click", "Show actions for Quote Line Items"))
        item = page.get_by_role("menuitem", name=re.compile(r"add products?", re.IGNORECASE))
        if await _click_visible(item):
            await session.settle(page)
            result.actions.append(FormAction("click", "Add Products"))


async def _choose_price_book(page: Page, session, result: FormFinishResult) -> None:
    combo = page.get_by_role("combobox", name=re.compile(r"price book", re.IGNORECASE))
    if not await _visible(combo):
        return
    if await combo.count():
        try:
            await combo.first.click()
            option = page.get_by_role("option").nth(1)
            if await option.count():
                label = (await option.inner_text()).strip()
                await option.click()
                result.actions.append(FormAction("select", "Price Book", label, "Selected the first available price book."))
        except PlaywrightError:
            pass
    await _click_visible(page.get_by_role("button", name=SAVE_NAME))
    await session.settle(page)


async def _open_stage_edit(page: Page, session, result: FormFinishResult) -> None:
    edit = page.get_by_role("button", name=re.compile(r"edit stage", re.IGNORECASE))
    if await _click_visible(edit):
        await session.settle(page)
        result.actions.append(FormAction("click", "Edit Stage", outcome="Opened the Opportunity edit form."))


async def _complete_opportunity_form(page: Page, session, needs: StepNeeds, result: FormFinishResult) -> None:
    if needs.stage:
        await _select_combobox(page, session, result, "Stage", needs.stage)
    if needs.fill_type_if_none:
        await _select_first_real_option(page, session, result, "Type")
    for name in needs.checkboxes:
        await _ensure_checked(page, session, result, name)
    if needs.amount:
        await _fill_named_field(page, session, result, "Amount", needs.amount)


async def _complete_lead_dropdowns(page: Page, session, needs: StepNeeds, result: FormFinishResult) -> None:
    names = list(needs.lead_dropdowns)
    if needs.save and await _lead_form_open(page):
        names = list(dict.fromkeys([*names, *LEAD_DROPDOWNS]))
    for name in names:
        await _select_first_real_option(page, session, result, name)


async def _save_if_open(page: Page, session, needs: StepNeeds, result: FormFinishResult) -> None:
    if not await _form_save_visible(page):
        return
    if await _click_visible(page.get_by_role("button", name=SAVE_NAME)):
        await session.settle(page)
        result.actions.append(FormAction("click", "Save", outcome="Clicked Save."))
        done = page.get_by_role("button", name=re.compile(r"^Done$", re.IGNORECASE))
        if await _click_visible(done):
            await session.settle(page)
            result.actions.append(FormAction("click", "Done"))


async def _upload_file(page: Page, session, result: FormFinishResult, path: str | None) -> None:
    """Attach the plan file to the open record, unless it is already listed there."""
    if not path:
        result.error = "The attachment file path is missing."
        return
    name = Path(path).name
    try:
        if await _until(page, lambda: _attachment_shown(page, name), PAGE_WAIT_S):
            return
        await _close_refused_upload(page, session, result)
        field = await _record_file_input(page)
        if field is None:
            await _click_visible(page.get_by_role("tab", name="Related", exact=True))
            await _until(page, lambda: _record_file_input(page), PAGE_WAIT_S)
            field = await _record_file_input(page)
        if field is None:
            result.error = "The open record has no file upload control."
            return
        # A refusal toast from an earlier attempt must not be read as the answer to this one.
        await _until(page, lambda: _no_refusal(page, session), PAGE_WAIT_S * 2)
        await field.set_input_files(path)
        refused = None

        async def finished():
            nonlocal refused
            text = await session.page_text(page) or ""
            found = UPLOAD_REFUSED.search(text)
            refused = found.group(0).strip() if found else None
            return bool(refused or UPLOAD_COUNT.search(text) or await _attachment_shown(page, name))

        ended = await _until(page, finished, UPLOAD_WAIT_S)
        if refused or not ended:
            result.error = f"Salesforce refused the file: {refused}" if refused else f"The upload of {name} did not finish."
            result.actions.append(FormAction("upload", "Upload Files", name, result.error))
            await _close_refused_upload(page, session, result)
            return
        result.actions.append(FormAction("upload", "Upload Files", name, "Uploaded the plan attachment."))
        if await _click_visible(page.get_by_role("button", name=re.compile(r"^Done$", re.IGNORECASE))):
            await session.settle(page)
            result.actions.append(FormAction("click", "Done"))
        await _until(page, lambda: _attachment_shown(page, name), PAGE_WAIT_S * 2)
    except PlaywrightError as exc:
        result.error = f"File upload failed: {exc.message.splitlines()[0]}"


async def _no_refusal(page: Page, session) -> bool:
    return not UPLOAD_REFUSED.search(await session.page_text(page) or "")


async def _until(page: Page, check, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        if await check():
            return True
        if time.monotonic() >= deadline:
            return False
        await page.wait_for_timeout(250)


async def _close_refused_upload(page: Page, session, result: FormFinishResult) -> None:
    if await _click_visible(page.get_by_role("button", name=re.compile(r"^Got It$", re.IGNORECASE))):
        await session.settle(page)
        result.actions.append(FormAction("click", "Got It", outcome="Closed the refused upload."))


async def _record_file_input(page: Page):
    """The file input of the open record.

    Lightning keeps earlier record pages in the document, so the first file
    input can belong to the Lead. Those pages are not rendered. The input
    itself is visually hidden, but on the open page it still has a box.
    """
    fields = page.locator("input[type='file']")
    other = None
    for index in range(await fields.count()):
        field = fields.nth(index)
        rank = await field.evaluate(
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


async def _attachment_shown(page: Page, filename: str) -> bool:
    """True when the open record lists the file. Salesforce shows `name` without its extension.

    The upload dialog also names a file it refused, so page text is not evidence.
    """
    stem, _, extension = filename.rpartition(".")
    listed = re.compile(rf"^\s*{re.escape(stem)}(?:\.{re.escape(extension)})?(?![\w-])", re.IGNORECASE)
    links = page.locator("a[href*='/ContentDocument/'], a[href*='/lightning/r/069']")
    try:
        for index in range(await links.count()):
            link = links.nth(index)
            if await link.is_visible() and listed.search(await link.inner_text()):
                return True
    except PlaywrightError:
        return False
    return False


async def _stage_shown(page: Page, session, stage: str) -> bool:
    """True when the saved Stage is this one. The sales path always lists every stage name."""
    wanted = re.compile(rf"\bStage\s*:?\s*{re.escape(stage)}\b", re.IGNORECASE)
    edit = page.get_by_role("button", name="Edit Stage", exact=True)
    try:
        fields = page.get_by_role("listitem").filter(has=edit)
        if await fields.count():
            return bool(wanted.search(await fields.last.inner_text()))
        path = page.get_by_role("listbox", name="Path Options")
        if await path.count():
            return bool(await path.first.get_by_role("option", name=stage, exact=True, selected=True).count())
    except PlaywrightError:
        return False
    return bool(wanted.search(await session.page_text(page) or ""))


async def _opportunity_saved(page: Page, session, needs: StepNeeds) -> bool:
    """True when the Stage and Amount this step asks for are already on the saved Opportunity."""
    if not needs.stage or await _form_save_visible(page) or not await _stage_shown(page, session, needs.stage):
        return False
    if not needs.amount:
        return True
    shown = re.findall(r"\bAmount\s*:?\s*\$?\s*(\d[\d,]*(?:\.\d+)?)", await session.page_text(page) or "")
    return any(float(value.replace(",", "")) == float(needs.amount) for value in shown)


async def _on_lead_record(page: Page) -> bool:
    try:
        return bool(LEAD_URL.search(page.url or "")) or "| lead |" in (await page.title() or "").lower()
    except PlaywrightError:
        return False


async def _lead_shown(page: Page, values: dict[str, str]) -> bool:
    """True when the open Lead record shows the entered name and a value in every entered field."""
    name = " ".join(values[key] for key in ("First Name", "Last Name") if values.get(key))
    try:
        if not await _visible(page.get_by_role("heading", name=name, exact=True).filter(visible=True)):
            return False
        for label, wanted in values.items():
            if label in ("First Name", "Last Name"):
                continue
            edit = page.get_by_role("button", name=f"Edit {label}", exact=True)
            rows = page.get_by_role("listitem").filter(has=edit).filter(visible=True)
            if not await rows.count():
                return False
            text = " ".join((await rows.last.inner_text()).split())
            if wanted and wanted not in text:
                return False
            # Any option is accepted for a dropdown, so only the row's own label is taken away.
            if not wanted and NONE_VALUE.match(re.sub(rf"\b(?:Edit )?{re.escape(label)}\b", "", text).strip()):
                return False
    except PlaywrightError:
        return False
    return True


async def _proven(
    page: Page, session, needs: StepNeeds, result: FormFinishResult, lead: dict[str, str] | None = None
) -> bool:
    """Whether the page shows the outcome itself, rather than only having no open form."""
    if needs.stage or needs.upload or needs.convert_opportunity_link:
        return True  # _observe only completes these from the record itself
    if needs.save:
        if lead and await _on_lead_record(page):
            if not await _until(page, lambda: _lead_shown(page, lead), PAGE_WAIT_S):
                return False
            result.actual = f"{result.actual} The saved Lead shows its name and a value in every entered field."
            return True
        if any(a.action == "click" and a.target == "Save" for a in result.actions):
            return True
        if needs.quote_name:
            return await _quote_record_link(page, needs.quote_name) is not None or needs.quote_name in (await session.page_state(page))[1]
        return False
    if needs.quantity:
        return True
    if needs.new_quote:
        return await _visible_field(page, "Quote Name") is not None
    return needs.add_products and await _visible(page.get_by_placeholder("Search Products..."))


async def _visible_field(page: Page, name: str):
    """The shown input with this label. A label lookup also finds inputs on hidden earlier pages."""
    try:
        for fields in (page.get_by_label(name), page.get_by_role("textbox", name=name), page.get_by_role("spinbutton", name=name)):
            for index in range(await fields.count()):
                field = fields.nth(index)
                if await field.is_visible() and await field.evaluate("el => ['INPUT', 'TEXTAREA'].includes(el.tagName)"):
                    return field
    except PlaywrightError:
        return None
    return None


async def _observe(page: Page, session, needs: StepNeeds) -> tuple[bool, str | None, str | None]:
    await session.settle(page)
    url, title = await session.page_state(page)
    text = await session.page_text(page) or ""
    lowered = text.lower()
    actual = f"Page: {title or 'untitled'} ({url})."
    if needs.convert_opportunity_link and not await _on_opportunity_page(page):
        return False, actual + " The Opportunity detail page is not open.", "The converted Opportunity page was not opened."
    if needs.new_quote and "quote name" not in lowered and "/quote/" not in (url or "").lower():
        return False, actual, "The Quote form did not open."
    if needs.stage and needs.save:
        if await _opportunity_edit_open(page) or await _form_save_visible(page):
            return False, actual + " The Opportunity edit form is still open.", "The Opportunity edit form was not saved."
        if not await _until(page, lambda: _stage_shown(page, session, needs.stage), PAGE_WAIT_S):
            return False, actual, f"The Opportunity page does not show Stage {needs.stage}."
        return True, actual + f" Stage {needs.stage} is visible on the saved Opportunity.", None
    if needs.stage and not await _until(page, lambda: _stage_shown(page, session, needs.stage), PAGE_WAIT_S):
        return False, actual, f"The Opportunity page does not show Stage {needs.stage}."
    if needs.upload:
        if not await _attachment_shown(page, needs.filename):
            return False, actual, f"{needs.filename} is not listed on the record."
        return True, actual + f" {needs.filename} is listed on the record.", None
    if needs.save:
        if await _snag_visible(page, session):
            return False, actual + " Save is still blocked by a required field.", "Salesforce still shows a save error."
        if await _form_save_visible(page):
            return False, actual + " The edit form is still open.", "The form was not saved."
        if needs.quote_detail:
            if not QUOTE_URL.search(url or ""):
                return False, actual + " The Quote detail page did not load.", "The Quote detail page did not load."
            if needs.quote_name and needs.quote_name not in f"{title or ''} {text}":
                return False, actual, f"The Quote detail page does not show {needs.quote_name}."
            if "opportunity" not in lowered:
                return False, actual, "The Quote detail page does not show the Opportunity."
            return True, actual + " The Quote detail page shows the quote name and Opportunity.", None
        return True, actual + " The form was saved.", None
    if needs.quantity and not needs.save and not await _quantity_shown(page, session, needs.quantity):
        return False, actual, f"Quantity {needs.quantity} was not observed."
    if needs.required:
        return True, actual, None
    return False, None, None


async def _opportunity_edit_open(page: Page) -> bool:
    url = (page.url or "").lower()
    try:
        title = (await page.title() or "").lower()
    except PlaywrightError:
        title = ""
    checkbox = page.get_by_role("checkbox", name="Budget Confirmed")
    amount = page.get_by_label("Amount")
    stage = page.get_by_role("combobox", name=re.compile(r"^Stage$", re.IGNORECASE))
    opportunity = "opportunity" in url or "opportunity" in title
    named = False
    try:
        named = bool(await checkbox.count() or await amount.count() or await stage.count())
    except PlaywrightError:
        named = False
    return opportunity and named and await _form_save_visible(page)


async def _lead_form_open(page: Page) -> bool:
    url = (page.url or "").lower()
    try:
        title = (await page.title() or "").lower()
    except PlaywrightError:
        title = ""
    return ("lead" in url or "lead" in title) and await _form_save_visible(page)


async def _form_save_visible(page: Page) -> bool:
    return await _visible(page.get_by_role("button", name=SAVE_NAME))


async def _snag_visible(page: Page, session) -> bool:
    text = await session.page_text(page) or ""
    return bool(SNAG.search(text))


async def _ensure_checked(page: Page, session, result: FormFinishResult, name: str) -> None:
    box = page.get_by_role("checkbox", name=name)
    try:
        if not await box.count():
            return
        target = box.first
        if await target.is_checked():
            return
        try:
            await target.check(force=True)
        except PlaywrightError:
            label = page.get_by_text(name, exact=True)
            if await label.count():
                await label.first.click()
        if await target.is_checked():
            result.actions.append(FormAction("check", name, outcome=f"{name} is checked."))
    except PlaywrightError:
        return


async def _fill_named_field(page: Page, session, result: FormFinishResult, name: str, value: str) -> None:
    field = await _visible_field(page, name)
    if field is None:
        return
    try:
        current = await field.input_value()
        if current.replace("$", "").replace(",", "").replace(".00", "") == value:
            return
        await field.click()
        await field.fill(value)
        result.actions.append(FormAction("fill", name, value, f"{name} set to {value}."))
    except PlaywrightError:
        return


def _is_quantity(text: str | None, quantity: str) -> bool:
    """True when the text shows this quantity (25 or 25.00), not a price, date, or longer number."""
    return bool(re.search(rf"(?<![\d.,$:/-]){re.escape(quantity)}(?:\.0+)?(?![\d,:/]|\.\d)", text or ""))


async def _quantity_input(page: Page):
    """The open Quantity editor. The grid also has a hidden column header labelled Quantity."""
    for role in ("textbox", "spinbutton"):
        fields = page.get_by_role(role, name=QUANTITY_FIELD)
        try:
            for index in range(await fields.count()):
                if await fields.nth(index).is_visible():
                    return fields.nth(index)
        except PlaywrightError:
            continue
    return None


async def _quantity_shown(page: Page, session, quantity: str) -> bool:
    try:
        field = await _quantity_input(page)
        if field is not None:
            return _is_quantity(await field.input_value(), quantity)
        cells = page.get_by_role("gridcell", name=re.compile(r"Edit Quantity", re.IGNORECASE))
        texts = [await cells.nth(i).inner_text() for i in range(await cells.count()) if await cells.nth(i).is_visible()]
    except PlaywrightError:
        return False
    if texts:
        return any(_is_quantity(text, quantity) for text in texts)
    return _is_quantity(await session.page_text(page), quantity)


async def _set_quantity(page: Page, session, result: FormFinishResult, quantity: str) -> None:
    try:
        field = await _quantity_input(page)
        if field is None:
            if await _quantity_shown(page, session, quantity):
                return
            if not await _click_visible(page.get_by_role("button", name=re.compile(r"^Edit Quantity", re.IGNORECASE))):
                return
            await session.settle(page)
            field = await _quantity_input(page)
            if field is None:
                return
        if not _is_quantity(await field.input_value(), quantity):
            await field.fill(quantity)
            result.actions.append(FormAction("fill", "Quantity", quantity, f"Quantity set to {quantity}."))
        await field.press("Tab")
        await session.settle(page)
    except PlaywrightError:
        return


async def _select_combobox(page: Page, session, result: FormFinishResult, name: str, value: str) -> None:
    combo = page.get_by_role("combobox", name=re.compile(rf"^{re.escape(name)}$", re.IGNORECASE))
    try:
        if not await combo.count():
            return
        current = await _combo_value(combo.first)
        if current == value:
            return
        tag = await combo.first.evaluate("el => el.tagName")
        if tag == "SELECT":
            await combo.first.select_option(label=value)
            result.actions.append(FormAction("select", name, value, f"{name} set to {value}."))
            return
        await combo.first.click()
        option = page.get_by_role("option", name=value, exact=True)
        if await option.count():
            await option.first.click()
            await session.settle(page)
            result.actions.append(FormAction("select", name, value, f"{name} set to {value}."))
    except PlaywrightError:
        return


async def _select_first_real_option(page: Page, session, result: FormFinishResult, name: str) -> None:
    combo = page.get_by_role("combobox", name=re.compile(rf"^{re.escape(name)}$", re.IGNORECASE))
    try:
        if not await combo.count():
            return
        current = await _combo_value(combo.first)
        if current and not NONE_VALUE.match(current):
            return
        tag = await combo.first.evaluate("el => el.tagName")
        if tag == "SELECT":
            labels = await combo.first.locator("option").all_inner_texts()
            choice = next((label.strip() for label in labels if label.strip() and not NONE_VALUE.match(label.strip())), None)
            if choice:
                await combo.first.select_option(label=choice)
                result.actions.append(FormAction("select", name, choice, f"{name} set to {choice}."))
            return
        await combo.first.click()
        options = page.get_by_role("option")
        count = await options.count()
        for index in range(count):
            label = (await options.nth(index).inner_text()).strip()
            if label and not NONE_VALUE.match(label):
                await options.nth(index).click()
                await session.settle(page)
                result.actions.append(FormAction("select", name, label, f"{name} set to {label}."))
                return
    except PlaywrightError:
        return


async def _combobox_is_none(page: Page, name: str) -> bool:
    combo = page.get_by_role("combobox", name=re.compile(rf"^{re.escape(name)}$", re.IGNORECASE))
    try:
        if not await combo.count():
            return False
        current = await _combo_value(combo.first)
        return not current or bool(NONE_VALUE.match(current))
    except PlaywrightError:
        return False


async def _combo_value(combo) -> str:
    try:
        tag = await combo.evaluate("el => el.tagName")
        if tag == "SELECT":
            return (await combo.evaluate("el => (el.options[el.selectedIndex] || {}).text || ''")).strip()
        return (await combo.inner_text()).strip()
    except PlaywrightError:
        return ""


async def _visible(locator) -> bool:
    try:
        return bool(await locator.count() and await locator.first.is_visible())
    except PlaywrightError:
        return False


async def _click_visible(locator) -> bool:
    try:
        count = await locator.count()
        for index in range(count - 1, -1, -1):
            item = locator.nth(index)
            if await item.is_visible():
                await item.click()
                return True
    except PlaywrightError:
        return False
    return False
