"""Salesforce Lightning form completion after an unfinished agent step."""

import asyncio
from pathlib import Path

import pytest

from regression_engine.agent.browser_session import ControlledBrowserSession
from regression_engine.agent.salesforce_form import finish_salesforce_step, open_awaited_quote, parse_step
from regression_engine.codegen.render import IMPORTS, RUNTIME
from regression_engine.config import Settings
from regression_engine.test_plan.agent_task import AgentStepInstruction

OPPORTUNITY_FORM = """<!doctype html>
<html>
  <head><title>Opportunity | Salesforce</title></head>
  <body>
    <div id="overlay">
      <p>We want to hear from you</p>
      <button type="button" id="close-overlay">Close</button>
    </div>
    <h1>Opportunity</h1>
    <p>Stage Prospecting</p>
    <button type="button" id="edit-stage">Edit Stage</button>
    <form id="edit" hidden>
      <label>Stage
        <select aria-label="Stage" role="combobox">
          <option>Prospecting</option>
          <option>Qualification</option>
        </select>
      </label>
      <label>Type
        <select aria-label="Type" role="combobox">
          <option>--None--</option>
          <option>Existing Customer - Upgrade</option>
        </select>
      </label>
      <label><input type="checkbox" aria-label="Budget Confirmed" style="opacity:0"> Budget Confirmed</label>
      <label><input type="checkbox" aria-label="Discovery Completed" style="opacity:0"> Discovery Completed</label>
      <label><input type="checkbox" aria-label="ROI Analysis Completed" style="opacity:0"> ROI Analysis Completed</label>
      <label>Amount <input aria-label="Amount" value="0"></label>
      <button type="button" id="save">Save</button>
      <button type="button">Cancel</button>
    </form>
    <script>
      document.getElementById("close-overlay").onclick = () => {
        document.getElementById("overlay").remove();
      };
      document.getElementById("edit-stage").onclick = () => {
        document.getElementById("edit").hidden = false;
      };
      document.getElementById("save").onclick = () => {
        const stage = document.querySelector("[aria-label=Stage]").value;
        const amount = document.querySelector("[aria-label=Amount]").value;
        const boxes = [...document.querySelectorAll("input[type=checkbox]")];
        if (stage !== "Qualification" || amount !== "1000" || boxes.some((box) => !box.checked)) {
          document.body.insertAdjacentHTML("beforeend", "<p>We hit a snag. Complete this field.</p>");
          return;
        }
        document.body.innerHTML = "<h1>Opportunity</h1><p>Stage Qualification</p><p>Amount 1000</p>";
        document.title = "Opportunity | Salesforce";
      };
    </script>
  </body>
</html>
"""

STEP = (
    "Click the Stage field or the Edit Stage button. Select Qualification. "
    "If Type is --None--, select the first available option other than --None--. "
    "Check Budget Confirmed, Discovery Completed, and ROI Analysis Completed. "
    "Type 1000 into Amount. Click Save immediately."
)
EXPECTED = "The Opportunity detail page shows Stage Qualification"


def test_parse_opportunity_stage_step():
    needs = parse_step(STEP, EXPECTED)
    assert needs.stage == "Qualification"
    assert needs.amount == "1000"
    assert needs.save
    assert needs.checkboxes == [
        "Budget Confirmed",
        "Discovery Completed",
        "ROI Analysis Completed",
    ]
    verify = parse_step("Verify the Stage field still displays Qualification", "Stage field displays Qualification")
    assert verify.stage == "Qualification"
    assert not verify.save
    assert not verify.open_stage_edit
    convert = parse_step(
        "Click the Convert button in the dialog",
        'Salesforce shows that the lead was converted, either as a toast or as the "Your lead has been converted" confirmation dialog',
    )
    assert not convert.convert_opportunity_link
    open_opp = parse_step(
        'If the "Your lead has been converted" confirmation dialog is open, click the Opportunity link in that dialog.',
        "Opportunity detail page displays",
    )
    assert open_opp.convert_opportunity_link
    quote_link = parse_step(
        "Verify Quote Creation and Opportunity Link\n"
        "1. Wait for the Quote detail page to load\n"
        "2. Verify the Quote name is displayed in the header\n"
        "3. Verify the Opportunity field on the Quote shows the correct Opportunity name",
        "Quote detail page displays; Quote name is visible in the header; Opportunity field displays the correct Opportunity",
    )
    assert not quote_link.convert_opportunity_link
    created = parse_step(
        "Create Quote\n3. Enter Quote Name: EmptyQuote_20261229223330\n4. Click Save.",
        "Quote is created and detail page loads; Quote Name is displayed in the header; Opportunity field is correctly populated",
    )
    assert created.quote_detail
    assert created.quote_name == "EmptyQuote_20261229223330"


@pytest.mark.browser
def test_engine_saves_an_unfinished_opportunity_form(tmp_path):
    async def run():
        settings = Settings(ZTR_OUTPUT_DIR=str(tmp_path), ZTR_HEADLESS=True)
        page_file = Path(tmp_path) / "opportunity.html"
        page_file.write_text(OPPORTUNITY_FORM, encoding="utf-8")
        async with ControlledBrowserSession(settings) as session:
            page = await session.first_page()
            await page.goto(page_file.as_uri())
            await page.get_by_role("button", name="Close").click()
            await page.get_by_role("button", name="Edit Stage").click()
            await page.get_by_label("Stage").select_option("Qualification")
            instruction = AgentStepInstruction(
                step_id="S2",
                order=2,
                instruction=STEP,
                expected_result=EXPECTED,
            )
            result = await finish_salesforce_step(page, session, instruction)
            body = await page.inner_text("body")
            return result, body

    result, body = asyncio.run(run())
    assert result.required
    assert result.completed, result.error
    assert "Stage Qualification" in body
    assert "Save" not in body


@pytest.mark.browser
def test_engine_does_not_pass_when_save_cannot_succeed(tmp_path):
    async def run():
        settings = Settings(ZTR_OUTPUT_DIR=str(tmp_path), ZTR_HEADLESS=True)
        page_file = Path(tmp_path) / "opportunity.html"
        broken = OPPORTUNITY_FORM.replace('amount !== "1000"', "true")
        page_file.write_text(broken, encoding="utf-8")
        async with ControlledBrowserSession(settings) as session:
            page = await session.first_page()
            await page.goto(page_file.as_uri())
            instruction = AgentStepInstruction(
                step_id="S2",
                order=2,
                instruction=STEP,
                expected_result=EXPECTED,
            )
            result = await finish_salesforce_step(page, session, instruction)
            body = await page.inner_text("body")
            return result, body

    result, body = asyncio.run(run())
    assert result.required
    assert not result.completed
    assert "Stage Qualification" not in body or "Save" in body


CONVERT_DIALOG = """<!doctype html>
<html>
  <head><title>Lead | Salesforce</title></head>
  <body>
    <div role="dialog">
      <h1>Your lead has been converted</h1>
      <div>Account <a href="#account" onclick="document.title='Account | Salesforce'">Test Company Inc</a></div>
      <div>Contact <a href="#contact" onclick="document.title='Contact | Salesforce'">TestFirst Lead</a></div>
      <div>Opportunity <a href="/lightning/r/Opportunity/006xx0000000001/view" onclick="event.preventDefault(); document.body.innerHTML='<h1>Opportunity</h1><p>Test Company Inc-</p>'; document.title='Test Company Inc- | Opportunity | Salesforce';">Test Company Inc-</a></div>
      <div>Owner <a href="/lightning/r/User/005xx0000000001/view" onclick="event.preventDefault(); document.body.innerHTML='<h1>shraddha M</h1>'; document.title='shraddha M | Salesforce';">shraddha M</a></div>
    </div>
  </body>
</html>
"""


@pytest.mark.browser
def test_convert_dialog_opens_the_opportunity_not_the_owner(tmp_path):
    async def run():
        settings = Settings(ZTR_OUTPUT_DIR=str(tmp_path), ZTR_HEADLESS=True)
        page_file = Path(tmp_path) / "convert.html"
        page_file.write_text(CONVERT_DIALOG, encoding="utf-8")
        async with ControlledBrowserSession(settings) as session:
            page = await session.first_page()
            await page.goto(page_file.as_uri())
            instruction = AgentStepInstruction(
                step_id="S3",
                order=3,
                instruction='If the "Your lead has been converted" confirmation dialog is open, click the Opportunity link in that dialog.',
                expected_result="Opportunity detail page displays",
            )
            result = await finish_salesforce_step(page, session, instruction)
            return result, await page.title(), await page.inner_text("body")

    result, title, body = asyncio.run(run())
    assert result.completed, result.error
    assert "Opportunity" in title
    assert "shraddha M" not in body


CONVERT_PAGE = """<!doctype html>
<html>
  <head><title>Lead | Salesforce</title></head>
  <body>
    <main>
      <a href="/lightning/r/006fj00000OLDOLDOLD/view">Test Company Inc-</a>
      <div role="dialog">
        <h1>Your lead has been converted</h1>
        <a href="/lightning/r/001fj00000ACCOUNT1/view">Test Company Inc</a>
        <a target="_blank" href="/lightning/r/006fj00000NEWOPPTY/view">Test Company Inc-</a>
        <a href="/lightning/r/005fj00000OWNERAAA/view">shraddha M</a>
      </div>
    </main>
  </body>
</html>
"""

STAGE_PAGE = """<!doctype html>
<html>
  <head><title>Opportunity | Salesforce</title></head>
  <body>
    <div role="listbox" aria-label="Path Options">
      <a role="option" class="tabHeader slds-path__link" title="Qualification">Qualification</a>
    </div>
    <button type="button" id="stage" role="combobox" aria-label="Stage">Prospecting</button>
    <div role="listbox" aria-label="Stage" id="stage-list" hidden>
      <lightning-base-combobox-item role="option" data-value="Prospecting">Prospecting</lightning-base-combobox-item>
      <lightning-base-combobox-item role="option" data-value="Qualification">Qualification</lightning-base-combobox-item>
    </div>
    <p id="chosen">Prospecting</p>
    <script>
      document.getElementById("stage").onclick = () => {
        document.getElementById("stage-list").hidden = false;
      };
      document.querySelector("lightning-base-combobox-item[data-value=Qualification]").onclick = () => {
        document.getElementById("chosen").textContent = "Qualification";
        document.getElementById("stage").textContent = "Qualification";
      };
      document.querySelector(".slds-path__link").onclick = () => {
        document.getElementById("chosen").textContent = "path";
      };
    </script>
  </body>
</html>
"""


def _serve(pages):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path.startswith("/lightning/r/006"):
                body = b"<!doctype html><html><head><title>Opportunity | Salesforce</title></head><body><h1>Opportunity</h1><p>Test Company Inc-</p></body></html>"
            else:
                body = pages.get(path, pages["/"]).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


@pytest.mark.browser
def test_converted_opportunity_click_uses_the_dialog_link():
    from playwright.sync_api import sync_playwright

    server = _serve({"/": CONVERT_PAGE, "/lead": CONVERT_PAGE})
    namespace = {"TIMEOUT_MS": 5000}
    exec(IMPORTS + "\n" + RUNTIME, namespace)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context()
            page = context.new_page()
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/lead")
            runner = namespace["Runner"](page)
            opened = namespace["open_converted_opportunity"](runner)
            url = opened.url
            title = opened.title()
            browser.close()
    finally:
        server.shutdown()
    assert "/lightning/r/006fj00000NEWOPPTY/view" in url
    assert "Opportunity" in title


@pytest.mark.browser
def test_stage_option_click_ignores_the_sales_path_tab(tmp_path):
    from playwright.sync_api import sync_playwright

    page_file = Path(tmp_path) / "stage.html"
    page_file.write_text(STAGE_PAGE, encoding="utf-8")
    namespace = {"TIMEOUT_MS": 5000}
    exec(IMPORTS + "\n" + RUNTIME, namespace)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(page_file.as_uri())
        page.get_by_role("combobox", name="Stage").click()
        namespace["click_listbox_option"](page, "Qualification")
        chosen = page.locator("#chosen").inner_text()
        browser.close()
    assert chosen == "Qualification"


@pytest.mark.browser
def test_generated_runtime_finishes_the_same_opportunity_form(tmp_path):
    from playwright.sync_api import sync_playwright

    page_file = Path(tmp_path) / "opportunity.html"
    page_file.write_text(OPPORTUNITY_FORM, encoding="utf-8")
    namespace = {}
    exec(IMPORTS + "\n" + RUNTIME, namespace)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(page_file.as_uri())
        namespace["complete_salesforce_form"](page, STEP, EXPECTED)
        body = page.inner_text("body")
        browser.close()
    assert "Stage Qualification" in body
    assert "Save" not in body


SAVED_OPPORTUNITY = """<!doctype html>
<html>
  <head><title>Opportunity | Salesforce</title></head>
  <body>
    <h1>Opportunity</h1>
    <p>Stage Qualification</p>
    <p>Amount $1,000.00</p>
    <button type="button" id="edit-stage">Edit Stage</button>
    <form id="edit" hidden>
      <label>Amount <input aria-label="Amount" value="1000"></label>
      <button type="button" id="save">Save</button>
    </form>
    <script>
      document.getElementById("edit-stage").onclick = () => {
        document.getElementById("edit").hidden = false;
        document.body.dataset.reopened = "yes";
      };
    </script>
  </body>
</html>
"""

QUOTE_LINKS = """<!doctype html>
<html>
  <head><title>Opportunity | Salesforce</title></head>
  <body>
    <h1>Opportunity</h1>
    <a href="/lightning/r/0Q0fj0000048NMvCAM/view" title="Quote_20261226014439">Quote_20261226014439</a>
    <a class="forceActionLink" href="javascript:void(0)" title="Quote_20261226014439">Quote_20261226014439</a>
  </body>
</html>
"""

QUOTE_RECORD = """<!doctype html>
<html>
  <head><title>Quote | Salesforce</title></head>
  <body><h1>Quote_20261226014439</h1><p>Opportunity Test Company Inc-</p></body>
</html>
"""


@pytest.mark.browser
def test_saved_opportunity_is_not_reopened_by_the_form_finisher():
    from playwright.sync_api import sync_playwright

    server = _serve({
        "/": SAVED_OPPORTUNITY,
        "/lightning/r/Opportunity/006fj00000Sp10MAAR/view": SAVED_OPPORTUNITY,
    })
    namespace = {}
    exec(IMPORTS + "\n" + RUNTIME, namespace)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(
                f"http://127.0.0.1:{server.server_address[1]}/lightning/r/Opportunity/006fj00000Sp10MAAR/view"
            )
            namespace["complete_salesforce_form"](page, STEP, EXPECTED)
            reopened = page.locator("body").get_attribute("data-reopened")
            save_visible = page.get_by_role("button", name="Save").count()
            browser.close()
    finally:
        server.shutdown()
    assert reopened is None
    assert save_visible == 0


@pytest.mark.browser
def test_quote_record_click_ignores_the_toast_link():
    from playwright.sync_api import sync_playwright

    server = _serve({
        "/": QUOTE_LINKS,
        "/lightning/r/Opportunity/006fj00000SpA0PAAV/view": QUOTE_LINKS,
        "/lightning/r/0Q0fj0000048NMvCAM/view": QUOTE_RECORD,
    })
    namespace = {}
    exec(IMPORTS + "\n" + RUNTIME, namespace)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(
                f"http://127.0.0.1:{server.server_address[1]}/lightning/r/Opportunity/006fj00000SpA0PAAV/view"
            )
            namespace["click_quote_record"](page, "Quote_20261226014439")
            url = page.url
            title = page.title()
            browser.close()
    finally:
        server.shutdown()
    assert "/lightning/r/0Q0fj0000048NMvCAM/view" in url
    assert title == "Quote | Salesforce"


@pytest.mark.browser
def test_amount_fill_keeps_or_replaces_the_requested_value(tmp_path):
    from playwright.sync_api import sync_playwright

    page_file = Path(tmp_path) / "amount.html"
    page_file.write_text(
        "<!doctype html><html><head><title>Opportunity | Salesforce</title></head>"
        "<body><label>Amount <input aria-label='Amount' value='1000'></label></body></html>",
        encoding="utf-8",
    )
    namespace = {}
    exec(IMPORTS + "\n" + RUNTIME, namespace)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(page_file.as_uri())
        amount = page.get_by_label("Amount")
        namespace["fill_lightning_amount"](amount, "1000")
        same = amount.input_value()
        namespace["fill_lightning_amount"](amount, "2500")
        replaced = amount.input_value()
        browser.close()
    assert same == "1000"
    assert replaced == "2500"


DELAYED_CONVERT = """<!doctype html>
<html>
  <head><title>Lead | Salesforce</title></head>
  <body>
    <main><p>Lead detail</p></main>
    <div role="dialog" aria-label="Your lead has been converted">
      <h1>Your lead has been converted</h1>
      <div id="cards">Loading</div>
    </div>
    <script>
      setTimeout(() => {
        document.getElementById("cards").innerHTML =
          '<a href="/lightning/r/006fj00000NEWOPPTY/view">Test Company Inc-</a>';
      }, 800);
    </script>
  </body>
</html>
"""

PRODUCT_GRID = """<!doctype html>
<html>
  <head><title>Quote | Salesforce</title></head>
  <body>
    <div role="dialog" aria-label="Add Products">
      <h2>Add Products</h2>
      <input placeholder="Search Products...">
      <label><input type="checkbox" aria-label="Select item GenWatt Diesel 1000kW"> GenWatt Diesel 1000kW</label>
    </div>
  </body>
</html>
"""


@pytest.mark.browser
def test_converted_opportunity_waits_for_the_dialog_link():
    from playwright.sync_api import sync_playwright

    server = _serve({
        "/": DELAYED_CONVERT,
        "/lead": DELAYED_CONVERT,
        "/lightning/r/006fj00000NEWOPPTY/view": (
            "<!doctype html><html><head><title>Opportunity | Salesforce</title></head>"
            "<body><h1>Opportunity</h1></body></html>"
        ),
    })
    namespace = {"TIMEOUT_MS": 5000}
    exec(IMPORTS + "\n" + RUNTIME, namespace)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/lead")
            runner = namespace["Runner"](page)
            opened = namespace["open_converted_opportunity"](runner)
            url = opened.url
            browser.close()
    finally:
        server.shutdown()
    assert "/lightning/r/006fj00000NEWOPPTY/view" in url


@pytest.mark.browser
def test_quote_product_can_be_selected_from_the_grid(tmp_path):
    from playwright.sync_api import sync_playwright

    page_file = Path(tmp_path) / "products.html"
    page_file.write_text(PRODUCT_GRID, encoding="utf-8")
    namespace = {}
    exec(IMPORTS + "\n" + RUNTIME, namespace)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(page_file.as_uri())
        namespace["select_quote_product"](page, "GenWatt Diesel 1000kW GC1060")
        checked = page.get_by_role("checkbox", name="Select item GenWatt Diesel 1000kW").is_checked()
        browser.close()
    assert checked


SAVED_QUOTE_ON_OPPORTUNITY = """<!doctype html>
<html>
  <head><title>Test Company Inc- | Opportunity | Salesforce</title></head>
  <body>
    <h1>Test Company Inc-</h1>
    <a href="javascript:void(0)">Quote_20261228121845</a>
    <div id="quotes">Loading</div>
    <script>
      setTimeout(() => {
        document.getElementById("quotes").innerHTML =
          '<a href="/lightning/r/0Q0fj0000049MevCAE/view">Quote_20261228121845</a>';
      }, 600);
    </script>
  </body>
</html>
"""
QUOTE_STEP = "Verify Quote Creation and Opportunity Link\n1. Wait for the Quote detail page to load"


def _open_quote(tmp_path, instruction, quote_name):
    server = _serve({
        "/": "<!doctype html><title>Quote | Salesforce</title><h1>Quote</h1>",
        "/lightning/r/Opportunity/006fj00000Sw6mTAAR/view": SAVED_QUOTE_ON_OPPORTUNITY,
    })

    async def run():
        settings = Settings(ZTR_OUTPUT_DIR=str(tmp_path), ZTR_HEADLESS=True)
        async with ControlledBrowserSession(settings) as session:
            page = await session.first_page()
            await page.goto(
                f"http://127.0.0.1:{server.server_address[1]}/lightning/r/Opportunity/006fj00000Sw6mTAAR/view"
            )
            action = await open_awaited_quote(page, session, instruction, quote_name)
            return action, page.url

    try:
        return asyncio.run(run())
    finally:
        server.shutdown()


@pytest.mark.browser
def test_step_waiting_for_the_quote_page_opens_the_saved_quote(tmp_path):
    action, url = _open_quote(tmp_path, QUOTE_STEP, "Quote_20261228121845")
    assert action is not None
    assert "/lightning/r/0Q0fj0000049MevCAE/view" in url


@pytest.mark.browser
def test_a_different_quote_is_not_opened(tmp_path, monkeypatch):
    monkeypatch.setattr("regression_engine.agent.salesforce_form.QUOTE_LINK_WAIT_S", 1.5)
    action, url = _open_quote(tmp_path, QUOTE_STEP, "Quote_20261228999999")
    assert action is None
    assert "/lightning/r/Opportunity/" in url


@pytest.mark.browser
def test_other_steps_do_not_open_the_quote(tmp_path):
    action, url = _open_quote(tmp_path, "Fill in Quote details and click Save", "Quote_20261228121845")
    assert action is None
    assert "/lightning/r/Opportunity/" in url


# The column header is labelled Quantity but hidden, and the editor exists only while it is open.
LINE_ITEM_GRID = """<!doctype html>
<html>
  <head><title>Quote_20261225122658 | Quote | Salesforce</title></head>
  <body>
    <div role="dialog" aria-label="Edit Selected Quote Line Items">
      <table role="grid">
        <tr><th scope="col" aria-label="Quantity" style="visibility:hidden">Quantity</th></tr>
        <tr><td role="gridcell" id="cell"><span id="shown"></span>
          <button type="button" id="edit">Edit Quantity: Item null</button></td></tr>
      </table>
      <div id="editor"></div>
    </div>
    <script>
      document.getElementById("edit").onclick = () => {
        document.getElementById("editor").innerHTML = '<input aria-label="Quantity *">';
        const input = document.querySelector("#editor input");
        input.focus();
        input.onblur = () => {
          const kept = REJECT ? "1" : input.value;
          document.getElementById("shown").textContent = kept + ".00";
          document.getElementById("editor").innerHTML = "";
        };
      };
    </script>
  </body>
</html>
"""
QUANTITY_STEP = "Set Quantity to 25\n1. In the Quantity field of the Quote Line Item, enter: 25."
QUANTITY_EXPECTED = "Quantity field displays 25"


def _grid_file(tmp_path, reject=False):
    page_file = Path(tmp_path) / "grid.html"
    page_file.write_text(LINE_ITEM_GRID.replace("REJECT", "true" if reject else "false"), encoding="utf-8")
    return page_file.as_uri()


@pytest.mark.browser
@pytest.mark.parametrize("already_entered", [True, False])
def test_generated_runtime_sets_quantity_despite_the_hidden_header(tmp_path, already_entered):
    from playwright.sync_api import sync_playwright

    namespace = {}
    exec(IMPORTS + "\n" + RUNTIME, namespace)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_default_timeout(3000)
        page.goto(_grid_file(tmp_path))
        if already_entered:
            page.get_by_role("button", name="Edit Quantity").click()
            page.get_by_role("textbox", name="Quantity *").fill("25")
            page.get_by_role("textbox", name="Quantity *").press("Tab")
        namespace["complete_salesforce_form"](page, QUANTITY_STEP, QUANTITY_EXPECTED)
        shown = page.locator("#shown").inner_text()
        browser.close()
    assert shown == "25.00"


@pytest.mark.browser
def test_generated_runtime_fails_when_the_grid_keeps_another_quantity(tmp_path):
    from playwright.sync_api import sync_playwright

    namespace = {}
    exec(IMPORTS + "\n" + RUNTIME, namespace)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(_grid_file(tmp_path, reject=True))
        with pytest.raises(AssertionError, match="does not show 25"):
            namespace["complete_salesforce_form"](page, QUANTITY_STEP, QUANTITY_EXPECTED)
        browser.close()


@pytest.mark.browser
@pytest.mark.parametrize("reject", [False, True])
def test_engine_checks_the_quantity_the_grid_shows(tmp_path, reject):
    async def run():
        settings = Settings(ZTR_OUTPUT_DIR=str(tmp_path), ZTR_HEADLESS=True)
        async with ControlledBrowserSession(settings) as session:
            page = await session.first_page()
            await page.goto(_grid_file(tmp_path, reject))
            instruction = AgentStepInstruction(
                step_id="S4", order=4, instruction=QUANTITY_STEP, expected_result=QUANTITY_EXPECTED,
            )
            return await finish_salesforce_step(page, session, instruction)

    result = asyncio.run(run())
    assert result.completed is not reject
