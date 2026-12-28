"""Engine actions on Salesforce steps: act only when told to, never twice, and pass only on evidence.

The pages copy what the live org showed: earlier record pages stay in the
document but hidden, an uploaded file is listed without its extension, and
the sales path names every stage whatever the saved Stage is.
"""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from regression_engine.agent.browser_agent import _CaseExecution
from regression_engine.agent.browser_session import ControlledBrowserSession
from regression_engine.agent.salesforce_form import FormFinishResult, finish_salesforce_step, lead_values, parse_step
from regression_engine.codegen.render import IMPORTS, RUNTIME
from regression_engine.codegen.steps import StepBuilder
from regression_engine.config import Settings
from regression_engine.dom.capture import RecordedEvent
from regression_engine.dom.interactions import group_events, infer_action
from regression_engine.models import Interaction, InteractionSource, Status
from regression_engine.test_plan import TestPlanReader
from regression_engine.test_plan.agent_task import ATTACHMENT_FILE, AgentStepInstruction, build_agent_task

PLAN = Path(__file__).resolve().parents[1] / "test_plans" / "LeadInitiation.txt"
NOTES = [f"Attachment file path: {ATTACHMENT_FILE}"]
UPLOAD = "Upload File\n1. Use the Quote Upload Files control.\n2. Upload the plan file test_proposal.pdf from the test data."
LOCATE = "Locate Attachments Section\n1. Locate the Files list if the upload control is not visible."
VERIFY = "Verify File Attachment\n1. Verify the uploaded file appears in the Attachments section"

QUOTE_PAGE = """<!doctype html>
<html><head><title>Quote_1 | Quote | Salesforce</title>
<style>.old { display: none } input[type=file] { position: absolute; width: 1px; height: 1px; opacity: 0 }</style></head>
<body data-uploads="">
  <div class="old"><article><h2>Files</h2><label>Upload Files <input type="file" id="lead"></label></article></div>
  <article><h2>Notes &amp; Attachments</h2><label>Upload Files <input type="file" id="quote"></label><div id="list">LISTED</div></article>
  <div id="dialog"></div>
  <script>
    const dialog = document.getElementById("dialog");
    const log = (id) => { document.body.dataset.uploads += id + " "; };
    const refuse = (what) => {
      dialog.innerHTML = '<div role="dialog"><p>test_proposal.pdf</p><p>Can\\'t upload test_proposal.pdf.</p>'
        + '<p>0 of 1 file uploaded</p><button>Got It</button></div>';
      dialog.querySelector("button").onclick = () => { dialog.innerHTML = ""; };
    };
    document.getElementById("lead").onchange = () => { log("lead"); refuse(); };
    document.getElementById("quote").onchange = () => {
      log("quote");
      if (REFUSE) { refuse(); return; }
      dialog.innerHTML = '<div role="dialog"><p>test_proposal.pdf</p><p>1 of 1 file uploaded</p><button>Done</button></div>';
      dialog.querySelector("button").onclick = () => {
        dialog.innerHTML = "";
        document.getElementById("list").innerHTML = FILE_LINK;
      };
    };
    const FILE_LINK = '<a href="/lightning/r/ContentDocument/069fj00000N72z7AAB/view"><div>test_proposal</div><p>Dec 28, 2026 599B pdf</p></a>';
    if (document.getElementById("list").textContent === "yes") document.getElementById("list").innerHTML = FILE_LINK;
  </script>
</body></html>
"""


def quote_page(refuse=False, listed=False):
    return QUOTE_PAGE.replace("REFUSE", str(refuse).lower()).replace("LISTED", "yes" if listed else "", 1)


OPPORTUNITY = """<!doctype html>
<html><head><title>Test Company Inc- | Opportunity | Salesforce</title></head>
<body data-clicks="">
  <div role="listbox" aria-label="Path Options">
    <a role="option" aria-selected="PROSPECTING">Prospecting</a><a role="option" aria-selected="QUALIFIED">Qualification</a>
  </div>
  <ul><li>Stage STAGE <button>Edit Stage</button></li><li>Amount $1,000.00 <button>Edit Amount</button></li></ul>
  <button>New Quote</button><button>Add Products</button>
  <script>
    document.querySelectorAll("button").forEach((b) => { b.onclick = () => { document.body.dataset.clicks += b.textContent + ";"; }; });
  </script>
</body></html>
"""


def opportunity_page(stage):
    qualified = stage == "Qualification"
    return (OPPORTUNITY.replace("STAGE", stage).replace("PROSPECTING", str(not qualified).lower())
            .replace("QUALIFIED", str(qualified).lower()))


def finish(tmp_path, html, step, expected="", agent_passed=False):
    async def run():
        page_file = Path(tmp_path) / "page.html"
        page_file.write_text(html, encoding="utf-8")
        async with ControlledBrowserSession(Settings(ZTR_OUTPUT_DIR=str(tmp_path), ZTR_HEADLESS=True)) as session:
            page = await session.first_page()
            await page.goto(page_file.as_uri())
            instruction = AgentStepInstruction(step_id="S1", order=1, instruction=step, expected_result=expected or None)
            result = await finish_salesforce_step(page, session, instruction, NOTES, agent_passed=agent_passed)
            return result, await page.evaluate("({...document.body.dataset})")

    return asyncio.run(run())


def script_finish(tmp_path, html, step, expected=""):
    """The same step in a generated script. Returns (error or None, page data)."""
    from playwright.sync_api import sync_playwright

    page_file = Path(tmp_path) / "page.html"
    page_file.write_text(html, encoding="utf-8")
    namespace = {"__file__": str(PLAN), "TIMEOUT_MS": 5000}
    exec(IMPORTS + "\n" + RUNTIME, namespace)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(page_file.as_uri())
        error = None
        try:
            namespace["complete_salesforce_form"](page, step, expected)
        except AssertionError as exc:
            error = str(exc)
        data = page.evaluate("({...document.body.dataset})")
        browser.close()
    return error, data


# ---------------------------------------------------------------- which steps the engine acts on

def test_every_plan_step_only_asks_for_what_it_says():
    plan = TestPlanReader(Settings()).read(PLAN)
    plan = getattr(plan, "plan", plan)
    found = {"upload": set(), "add_products": set(), "new_quote": set(), "quantity": {}}
    for case in plan.test_cases:
        for step in case.steps:
            needs = parse_step(step.description, step.expected_result)
            for key in ("upload", "add_products", "new_quote"):
                if getattr(needs, key):
                    found[key].add(f"{case.id}-{step.id}")
            if needs.quantity:
                found["quantity"][f"{case.id}-{step.id}"] = needs.quantity
    assert found["upload"] == set()  # the plan no longer attaches a file
    assert found["add_products"] == {"S1-TC5-S2", "S4-TC1-S1", "S6-TC1-S1", "S6-TC1-S2"}
    assert found["new_quote"] == {"S1-TC4-S1", "S3-TC1-S1"}
    assert found["quantity"] == {"S1-TC5-S4": "25", "S4-TC1-S1": "10", "S6-TC1-S1": "25", "S6-TC1-S2": "10"}


# ---------------------------------------------------------------- attachments

@pytest.mark.browser
def test_upload_goes_to_the_open_quote_not_the_hidden_lead(tmp_path):
    result, data = finish(tmp_path, quote_page(), UPLOAD)
    assert result.completed and result.proven, result.error
    assert data["uploads"].split() == ["quote"]


@pytest.mark.browser
@pytest.mark.parametrize("step", [LOCATE, VERIFY])
def test_steps_that_only_look_do_not_upload(tmp_path, step):
    result, data = finish(tmp_path, quote_page(), step, "File name matches the uploaded file (test_proposal.pdf)")
    assert not result.required
    assert data["uploads"] == ""


@pytest.mark.browser
@pytest.mark.parametrize("agent_passed", [True, False])
def test_an_attached_file_is_recognised_and_not_uploaded_again(tmp_path, agent_passed):
    result, data = finish(tmp_path, quote_page(listed=True), UPLOAD, agent_passed=agent_passed)
    assert result.completed, result.error
    assert data["uploads"] == ""


@pytest.mark.browser
def test_a_refused_upload_fails_with_the_salesforce_message(tmp_path):
    result, _ = finish(tmp_path, quote_page(refuse=True), UPLOAD)
    assert not result.completed and not result.proven
    assert "Can't upload test_proposal.pdf" in result.error


@pytest.mark.browser
def test_script_uploads_once_to_the_open_quote(tmp_path):
    error, data = script_finish(tmp_path, quote_page(), UPLOAD)
    assert error is None
    assert data["uploads"].split() == ["quote"]


@pytest.mark.browser
def test_script_does_not_upload_in_a_step_that_only_looks(tmp_path):
    error, data = script_finish(tmp_path, quote_page(), LOCATE)
    assert error is None
    assert data["uploads"] == ""


@pytest.mark.browser
def test_script_fails_when_salesforce_refuses_the_file(tmp_path):
    error, _ = script_finish(tmp_path, quote_page(refuse=True), UPLOAD)
    assert "refused the file" in error


@pytest.mark.browser
@pytest.mark.parametrize("listed", [True, False])
def test_script_checks_the_file_is_listed(tmp_path, listed):
    page = quote_page(listed=listed)
    error, data = script_finish(tmp_path, page, VERIFY, "File name matches the uploaded file (test_proposal.pdf)")
    assert (error is None) is listed
    assert data["uploads"] == ""


def test_choosing_a_file_is_recorded_as_an_upload():
    descriptor = {"tag": "input", "type": "file", "value_present": True}
    events = [
        RecordedEvent({"type": kind, "ref": "E1", "details": {"trusted": True}, "descriptor": descriptor}, None)
        for kind in ("input", "change")
    ]
    assert infer_action(group_events(events)[0])[0] == "upload"


# ---------------------------------------------------------------- saved Stage

STAGE_STEP = "1. Click the Edit Stage button. Select Qualification. Click Save."
STAGE_EXPECTED = "The Opportunity detail page shows Stage Qualification"


@pytest.mark.browser
@pytest.mark.parametrize("stage, saved", [("Qualification", True), ("Prospecting", False)])
def test_stage_is_read_from_the_field_not_the_sales_path(tmp_path, stage, saved):
    result, data = finish(tmp_path, opportunity_page(stage), STAGE_STEP, STAGE_EXPECTED)
    assert result.completed is saved
    assert ("Edit Stage" in data["clicks"]) is not saved  # a saved Opportunity is not reopened


@pytest.mark.browser
@pytest.mark.parametrize("stage, saved", [("Qualification", True), ("Prospecting", False)])
def test_script_reads_the_stage_field(tmp_path, stage, saved):
    error, _ = script_finish(tmp_path, opportunity_page(stage), STAGE_STEP, STAGE_EXPECTED)
    assert (error is None) is saved


# ---------------------------------------------------------------- no second record

CREATE_QUOTE = "Create Quote\n1. Click New Quote.\n2. Enter Quote Name: EmptyQuote_20261228150000\n3. Click Save."
CHECK_EMPTY = "Verify Empty Quote Line Items\n1. Verify the section is empty"


@pytest.mark.browser
@pytest.mark.parametrize("agent_passed", [True, False])
def test_a_finished_quote_is_not_created_again(tmp_path, agent_passed):
    _, data = finish(tmp_path, opportunity_page("Qualification"), CREATE_QUOTE, agent_passed=agent_passed)
    assert data["clicks"] == ""


@pytest.mark.browser
def test_checking_an_empty_list_does_not_open_add_products(tmp_path):
    _, data = finish(tmp_path, opportunity_page("Qualification"), CHECK_EMPTY, "Add Product button is available")
    assert data["clicks"] == ""


@pytest.mark.browser
@pytest.mark.parametrize("step", [CREATE_QUOTE, CHECK_EMPTY])
def test_script_does_not_start_a_second_record(tmp_path, step):
    _, data = script_finish(tmp_path, opportunity_page("Qualification"), step, "Add Product button is available")
    assert data["clicks"] == ""


@pytest.mark.browser
def test_no_open_form_is_not_proof_that_a_save_happened(tmp_path):
    result, _ = finish(tmp_path, opportunity_page("Qualification"), CREATE_QUOTE)
    assert not result.proven


# ---------------------------------------------------------------- agent verdict against engine evidence

@pytest.mark.parametrize("agent, completed, proven, expected", [
    (Status.FAILED, True, False, Status.FAILED),   # no evidence: the agent's failure stands
    (Status.FAILED, True, True, Status.PASSED),    # the record shows the result
    (Status.PASSED, True, False, Status.PASSED),
    (Status.PASSED, False, False, Status.FAILED),  # the page contradicts the agent
])
def test_a_failed_step_passes_only_on_proof(monkeypatch, agent, completed, proven, expected):
    async def finished(*args, **kwargs):
        return FormFinishResult(required=True, completed=completed, proven=proven, actual="page", error=None if completed else "no")

    async def current_page():
        return None

    monkeypatch.setattr("regression_engine.agent.browser_agent.finish_salesforce_step", finished)
    case = SimpleNamespace(_current_page=current_page, session=None, task=SimpleNamespace(test_data_notes=[]),
                           _entered_lead=lambda instruction: {})
    step = SimpleNamespace(actions=[], checks=[], actual_result=None, executed_by=None)
    instruction = SimpleNamespace(expected_result=None)
    status, _ = asyncio.run(_CaseExecution._finish_salesforce(case, instruction, step, agent, "agent error"))
    assert status == expected


# ---------------------------------------------------------------- saved Lead

SAVE_LEAD = "Save Lead\n1. Click the Save button. Do not leave the Lead form unsaved.\n2. Wait for the Lead detail page to load"
LEAD = {
    "First Name": "TestFirst", "Last Name": "TestLead_20261228172653", "Company": "Test Company Inc",
    "Email": "testlead_20261228172653@example.com", "Phone": "+1-555-0100",
    "Budget Confirmed": "", "Preferred Contact Method": "", "Purchase Timeframe": "",
}
SAVED = {**LEAD, "Budget Confirmed": "Yes", "Preferred Contact Method": "Phone", "Purchase Timeframe": "Immediate"}


def lead_page(late=False, **changes):
    """A saved Lead, after an earlier Lead that Lightning keeps hidden in the document."""
    def record(values):
        name = f"{values['First Name']} {values['Last Name']}"
        rows = "".join(f"<li><span>{k}</span> <span class='v'>{v}</span> <button>Edit {k}</button></li>"
                       for k, v in values.items() if k not in ("First Name", "Last Name"))
        return f"<h1>{name}</h1><ul>{rows}</ul>"

    values = {**SAVED, **{k.replace("_", " "): v for k, v in changes.items()}}
    script = """<script>
      const cells = [...document.querySelectorAll("#open .v")], saved = cells.map((c) => c.textContent);
      cells.forEach((c) => { c.textContent = ""; });
      setTimeout(() => cells.forEach((c, i) => { c.textContent = saved[i]; }), 1500);
    </script>""" if late else ""
    return (f"<!doctype html><html><head><title>TestFirst {values['Last Name']} | Lead | Salesforce</title></head><body>"
            f"<div style='display:none'>{record(SAVED)}</div><div id='open'>{record(values)}</div>{script}</body></html>")


def finish_lead(tmp_path, html):
    async def run():
        page_file = Path(tmp_path) / "lead.html"
        page_file.write_text(html, encoding="utf-8")
        async with ControlledBrowserSession(Settings(ZTR_OUTPUT_DIR=str(tmp_path), ZTR_HEADLESS=True)) as session:
            page = await session.first_page()
            await page.goto(page_file.as_uri())
            instruction = AgentStepInstruction(step_id="S5", order=5, instruction=SAVE_LEAD)
            return await finish_salesforce_step(page, session, instruction, NOTES, lead=LEAD)

    return asyncio.run(run())


def test_the_entered_lead_is_read_from_the_plan():
    plan = TestPlanReader(Settings()).read(PLAN)
    task = build_agent_task(plan, plan.get_test_case("S6-TC1"))
    save = next(s for s in task.setup_steps if s.step_id == "SETUP-S1-TC1-S5")
    entered = _CaseExecution._entered_lead(SimpleNamespace(task=task), save)
    assert list(entered) == list(LEAD)
    assert entered["Last Name"].startswith("TestLead_2") and entered["Company"] == "Test Company Inc"
    assert entered["Purchase Timeframe"] == ""

    second = build_agent_task(plan, plan.get_test_case("S2-TC1"))
    entered = _CaseExecution._entered_lead(SimpleNamespace(task=second), second.steps[0])
    assert list(entered) == list(LEAD) and entered["Last Name"].startswith("TestLead2_")
    assert lead_values("Click Save.") == {}


@pytest.mark.browser
@pytest.mark.parametrize("late", [False, True])
def test_a_saved_lead_outranks_an_agent_that_missed_its_values(tmp_path, late):
    result = finish_lead(tmp_path, lead_page(late=late))
    assert result.completed and result.proven


@pytest.mark.browser
@pytest.mark.parametrize("changes", [
    {"Budget_Confirmed": ""}, {"Purchase_Timeframe": "--None--"}, {"Email": "other@example.com"},
    {"Last_Name": "TestLead_20261228111111"},
])
def test_a_lead_with_a_missing_or_wrong_value_stays_failed(tmp_path, changes):
    assert not finish_lead(tmp_path, lead_page(**changes)).proven


# ---------------------------------------------------------------- page refresh in scripts

@pytest.mark.parametrize("key, reload", [("F5", True), ("Ctrl+R", True), ("Control+Shift+R", True), ("Enter", False)])
def test_a_reported_refresh_is_not_a_key_press_on_an_element(key, reload):
    item = Interaction(sequence=1, step_id="S3", action="press_key", element_ref="E30", source=InteractionSource.AGENT_REPORTED)
    step = SimpleNamespace(result=SimpleNamespace(actions=[SimpleNamespace(action="press_key", value=key)]))
    assert StepBuilder._reported_reload(step, item) is reload


# ---------------------------------------------------------------- deleting a line item in scripts

LINE_ITEMS = """<!doctype html><html><head><title>Quote_1 | Quote | Salesforce</title></head><body data-clicks="">
  <button onclick="log('QUOTE')">Delete</button>
  <div role="tablist"><a role="tab" aria-selected="true">Related</a><a role="tab" aria-selected="false">Details</a></div>
  <h2>Quote Line Items (<span id="n">2</span>)</h2>
  <table role="grid"><tr id="other"><td>GenWatt Diesel 10kW</td><td><button>Show Actions</button></td></tr>
  <tr id="row"><td>GenWatt Diesel 1000kW</td><td><button onclick="menu()">Show Actions</button></td></tr></table>
  <ul><li>Total Price $TOTAL</li><li>Grand Total <b>$TOTAL</b></li></ul><div id="layer"></div>
  <script>
    const layer = document.getElementById("layer");
    const log = (what) => { document.body.dataset.clicks += what + ";"; };
    const menu = () => { layer.innerHTML = '<div role="menu"><a role="menuitem" onclick="ask()">Delete</a></div>'; };
    const ask = () => { layer.innerHTML = ""; setTimeout(() => {
      layer.innerHTML = '<div role="dialog"><p>Are you sure you want to delete this quote line item?</p><button onclick="remove_()">Delete</button></div>';
    }, 700); };
    const remove_ = () => { log("ITEM"); layer.innerHTML = ""; if (WORKS) {
      document.getElementById("row").remove(); document.getElementById("n").textContent = "1"; } };
  </script></body></html>"""


def run_helper(tmp_path, html, name, *args):
    from playwright.sync_api import sync_playwright

    page_file = Path(tmp_path) / "items.html"
    page_file.write_text(html, encoding="utf-8")
    namespace = {"__file__": str(PLAN), "TIMEOUT_MS": 5000}
    exec(IMPORTS + "\n" + RUNTIME, namespace)
    until = namespace["_until"]
    namespace["_until"] = lambda page, check, seconds: until(page, check, min(seconds, 3))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(page_file.as_uri())
        try:
            namespace[name](page, *args)
            error = None
        except AssertionError as exc:
            error = str(exc)
        clicks = page.evaluate("document.body.dataset.clicks")
        browser.close()
    return error, clicks


@pytest.mark.browser
@pytest.mark.parametrize("works", [True, False])
def test_script_deletes_the_line_item_and_never_the_quote(tmp_path, works):
    html = LINE_ITEMS.replace("WORKS", str(works).lower())
    error, clicks = run_helper(tmp_path, html, "delete_quote_line_item", "GenWatt Diesel 1000kW")
    assert (error is None) is works, error
    assert clicks == "ITEM;"


@pytest.mark.browser
def test_script_checks_the_quote_is_empty(tmp_path):
    full = LINE_ITEMS.replace("WORKS", "true").replace("TOTAL", "10.00")
    assert "still lists 2" in run_helper(tmp_path, full, "expect_no_line_items")[0]
    assert run_helper(tmp_path, full, "expect_zero_quote_total")[0]
    empty = LINE_ITEMS.replace("WORKS", "true").replace("TOTAL", "0.00").replace(">2<", ">0<")
    assert run_helper(tmp_path, empty, "expect_no_line_items")[0] is None
    assert run_helper(tmp_path, empty, "expect_zero_quote_total")[0] is None


# ---------------------------------------------------------------- choosing an existing Account in scripts

CONVERT_LEAD = """<!doctype html><html><head><title>Lead | Salesforce</title><style>
    .slds-radio { position: relative; display: block; height: 30px; }
    .slds-radio input { position: absolute; left: 0; top: 0; width: 1px; height: 1px; margin: 0; }
    .cover { position: absolute; left: 0; top: 0; width: 12px; height: 12px; }
    .slds-radio label { position: absolute; left: 20px; top: 0; }
  </style></head><body data-clicks="">
  <div role="listbox" hidden><a role="option">Test Company Inc</a></div>
  <div role="dialog" aria-label="Convert Lead">
    <span class="slds-radio"><input type="radio" id="162:1;a" name="new" checked><i class="cover"></i>
      <label for="162:1;a">Create New Account</label></span>
    <span class="slds-radio"><input type="radio" id="163:2;a" name="old"><i class="cover"></i>
      <label for="163:2;a">Choose Existing Account</label></span>
    <div id="lookup"><input role="combobox" aria-label="Account Search" onkeyup="search(this.value)"><ul role="listbox" id="found"></ul></div>
  </div>
  <script>
    let timer;
    const search = (text) => { clearTimeout(timer); timer = setTimeout(() => {
      if (text === "Test Company Inc") document.getElementById("found").innerHTML =
        '<li><a role="option">Search for "Test Company Inc" in Account</a></li>' +
        '<li><a role="option" onclick="pick()">Test Company Inc</a></li>'.repeat(3); }, 700); };
    const pick = () => { document.body.dataset.clicks += "PICKED;";
      document.getElementById("lookup").innerHTML =
        '<ul aria-label="Account Search - Current Selection: Test Company Inc"><li>Test Company Inc</li></ul>'; };
  </script></body></html>"""


@pytest.mark.browser
def test_script_chooses_the_existing_account(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    page_file = Path(tmp_path) / "convert.html"
    page_file.write_text(CONVERT_LEAD, encoding="utf-8")
    namespace = {"__file__": str(PLAN), "TIMEOUT_MS": 5000}
    exec(IMPORTS + "\n" + RUNTIME, namespace)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(page_file.as_uri())
        radio = page.get_by_role("radio", name="Choose Existing Account", exact=True)
        radio.click(force=True)
        assert not radio.is_checked()  # the click that failed on Salesforce
        namespace["check_control"](radio)
        search = page.get_by_role("combobox", name="Account Search", exact=True)
        namespace["type_lookup"](search, "Test Company Inc")
        namespace["click_listbox_option"](page, "Test Company Inc")
        chosen = page.get_by_role("list", name="Account Search - Current Selection: Test Company Inc", exact=True)
        expect(chosen).to_be_visible()
        clicks = page.evaluate("document.body.dataset.clicks")
        browser.close()
    assert clicks == "PICKED;"


@pytest.mark.browser
def test_script_fails_when_the_account_is_not_found(tmp_path):
    error, clicks = run_helper(tmp_path, CONVERT_LEAD, "click_listbox_option", "Another Company")
    assert "was not found" in error
    assert clicks == ""
