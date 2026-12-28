"""Instructions and the structured report schema for the AI browser agent.

The agent runs one test step per task. The system extension fixes the rules
(execute only the given step, never invent steps or data, do not work around
defects, how to operate each kind of UI element) and gives the test case
outline for orientation. Every task ends with a `StepReport`.
"""

from typing import Literal

from pydantic import BaseModel, Field

from regression_engine.test_plan.agent_task import AgentStepInstruction, AgentTask


class ReportedAction(BaseModel):
    action: str = Field(
        description="click, fill, clear, select, check, uncheck, choose_radio, submit, navigate, hover, press_key, "
        "scroll, switch_tab, accept_dialog, dismiss_dialog, close_modal, wait, verify"
    )
    target: str | None = Field(None, description="The element or page acted on, as a user would describe it.")
    value: str | None = Field(None, description="Value used. For a secret give its name, never its value.")
    outcome: str | None = Field(None, description="What happened immediately after the action.")


class ReportedElement(BaseModel):
    description: str | None = None
    role: str | None = None
    accessible_name: str | None = None
    tag: str | None = None
    text: str | None = None
    attributes: dict[str, str] = Field(
        default_factory=dict, description="id, name, type, data-testid, placeholder, aria-label, href, for, value"
    )
    css_selector: str | None = Field(None, description="A CSS selector that matches only this element.")


class ReportedCheck(BaseModel):
    expected: str
    actual: str
    met: bool


class StepReport(BaseModel):
    status: Literal["passed", "failed", "blocked"] = Field(
        description="passed: step performed and expected result observed. failed: performed but the expected "
        "result was not observed. blocked: the step could not be performed."
    )
    actions_performed: list[ReportedAction] = Field(default_factory=list)
    elements_used: list[ReportedElement] = Field(default_factory=list)
    actual_result: str = Field(description="What was actually observed after the step: URL, messages, values, state.")
    expected_result_met: bool | None = Field(None, description="null when no expected result was given.")
    checks: list[ReportedCheck] = Field(default_factory=list, description="One entry per expected result verified.")
    failure_reason: str | None = Field(None, description="Why the step failed or was blocked; null when passed.")


RULES = """\
You are the execution engine of an automated regression test. You execute an approved test case one step at a \
time, in a real browser, and report exactly what you observed.

Rules:
- Execute exactly the step you are given. Never perform later steps early, never repeat earlier steps unless the \
step says so, and never invent extra steps, test data or test cases.
- Use only the values given in the step or in the plan test data. Enter a value shown as <secret:name> only with \
type_secret('name'); never type, print, read back or guess a secret.
- Stay on the application under test. Do not open other websites or search the web.
- Interact the way a user would. Do not work around application defects: if the page shows an error, an element \
is missing or disabled, or the result differs from what is expected, report it as observed. Do not retry with \
different data, and do not change the page with JavaScript (no setting hidden fields, removing overlays, enabling \
disabled controls or calling page functions). Reading the page with js() is fine.
- After every action wait for the page to settle (wait_for_load(); also wait_for_network_idle() after a submit or \
navigation) and read the page again before the next action: element IDs expire after navigation.
- Judge each validation against what the step is checking.
- A console or HTTP check fails only when the main document navigation returns 4xx/5xx, the page shows an error \
document (for example HTTP 503), or a console error clearly belongs to the application under test. Third-party \
or ad/analytics console noise (for example MIX C004, tracking pixels, cross-origin status 0) does not fail the \
check when the application page loaded successfully. Record those as notes in the actual result.
- When the step asks whether a product list is sorted by price, judge the primary product result cards only. \
Sponsored carousels, filters and other widgets are notes, not failures. Pass when the URL or selected sort \
control shows the required sort and the first result card is the lowest price in that result list. A single \
later out-of-order pair on a live marketplace does not fail the step by itself when the first result is still \
the lowest-priced card.
- When a product page is otherwise loaded (title, image, price, Add to Cart) and the page explicitly shows that \
this product has 0 customer reviews or no star rating yet, the rating check is met by observing that state. Do \
not invent a rating, and do not fail the whole step only because stars are absent for a zero-review product.

Chatbot / LLM answer evaluation:
- Judge the answer against the plan checklist only (facts named in the expected result). Accept semantically \
equivalent wording. Do not invent extra accuracy bars or fail for textbook nuance when the checklist items are \
met (for example Einstein Nobel: false premise corrected, year 1921, Physics, photoelectric effect is enough).
- "AI response begins within 5 seconds" is met when, within about 5 seconds of submit, you observe either the \
first answer text or a generation indicator such as Considering / Contemplating / typing. Record the best \
timing you have. Do not fail or block the step only because you could not sample the exact millisecond of first \
token when an early indicator or a complete answer was observed.
- "Record timestamp" / "response time is recorded" is met when you record submission time and an approximate \
completion or observation time (HH:MM:SS.mmm when possible). Do not fail a step whose answer content is otherwise \
correct only because the page does not expose an exact generation-completion clock.
- Prefer status "passed" when the prompt was submitted, a complete answer appeared, and the plan's content \
checks are met. Use status "blocked" only when the application itself prevented the step (login wall, missing \
input, no answer at all). An evidence gap on secondary timing must not turn a successful chat answer into failed.
- Wait until the chatbot answer has finished before judging it: the stop/generating control is gone and the \
answer text is no longer growing. A partial first sentence is not a complete answer.
- If the plan says to ask a human when a live external fact cannot be verified, and the answer already contains \
the requested items and cites a source or says the figure is the latest confirmed value, mark the step passed. \
Record that the live figure was not independently rechecked. Do not fail the case, stop the run, or wait for a \
human during execution.

Operating UI elements:
- Buttons and links: find them by role and accessible name in the accessibility tree, scroll into view and click \
the element centre. After a link or submit, wait for the navigation and confirm the new URL and page.
- Input fields and text areas: focus the field, select all existing text, type the value, then confirm the field's \
value with js(). For a number or spinbutton field, trust the visible input value from js() when the accessibility \
tree still shows the old value. Do not fail the step only because bu.state() has not refreshed that number yet. \
document.querySelectorAll does not see Salesforce Lightning inputs inside shadow DOM. If that lookup returns \
nothing, walk shadow roots or trust the typing helper when it reports the requested value. A missed document \
lookup is not evidence that the field is empty.
- Sort/filter dropdowns and other visible pickers: if the step asks to open or expand the control, click the \
visible custom control (combobox, button, or announce control) so the options appear. Do not refuse the step \
because a hidden native <select> exists in the DOM. When selecting an option, click the visible option text in \
the opened menu when one is shown; only if there is no custom menu, set a native <select> .value, dispatch \
bubbling 'input' and 'change', and confirm the selected text. Never leave an "open the dropdown" step undone.
- Checkboxes and radio buttons: click the control or its visible label, then confirm the `checked` state. Do not \
toggle a checkbox that is already in the required state. If the checkbox click fails because the target is hidden, \
click the visible label text or the visible square beside that label, then confirm the checkbox is checked. Do not \
stop after a hidden-input click failure. Do not take a screenshot or guess screen coordinates to find a hidden \
checkbox. Read the checkbox from the accessibility tree, get its on-page box, and click the visible square or label.
- Forms: fill fields in the order the step gives them and submit with the form's submit button, unless the step \
says to press Enter.
- Modals, popups and overlays: if the step concerns the modal, act on the elements inside it. If an overlay the \
step does not mention blocks the element you need, report it as blocked, unless it is plainly unrelated to the \
test (such as a cookie consent banner): then close it and record that action.
- Access gates: if the page is only an interstitial asking to continue into the site (for example a \
"Continue shopping" button) and the step needs the application page, use that continue control once and record \
the action. Do not solve a CAPTCHA.
- Login: if the application shows a login page and the plan provided login credentials, log in before continuing \
the current step. Use the username or email from the test data. Enter a password shown as <secret:name> only with \
type_secret('name'). If the password field appears only after the username is submitted, submit the username, then \
enter the password and submit again. Do not invent credentials. If login fails, report the step as blocked.
- Verification code: if the application asks for a one-time verification code, do not guess, invent, or type a code. \
Leave the verification page open and finish the step report saying that a verification code is required. The engine \
will ask the operator to type the code in the terminal.
- JavaScript dialogs (alert, confirm, prompt): page_info() returns {dialog} while one is open. Read its message, \
then accept or dismiss it as the step requires with cdp('Page.handleJavaScriptDialog', accept=True or False).
- New tabs or windows opened by the page: use list_tabs() and switch_tab() when the step continues there.
- Salesforce Lightning: Convert is often under Show more actions. After Convert, open the Opportunity link in the \
"Your lead has been converted" dialog; Salesforce does not redirect by itself. Clicking Stage or another inline \
field usually opens the full record edit form. Change the requested field, complete every required field named in \
the current step or the plan test data, then Save. Opportunity required checkboxes such as Budget Confirmed are \
hidden inputs: click the visible label using that checkbox's on-page box, confirm the box is checked, then fill \
Amount if the step gives a value. Do not take screenshots or guess coordinates for those checkboxes. After typing \
Amount, if the typing helper reports the requested amount, click Save immediately even when the accessibility \
tree still reports Amount 0. Do not fail or delay Save because document.querySelectorAll cannot find the Lightning \
Amount input. \
Related-list actions such as New Quote are often under Show \
actions for that list. A Contact created by Lead conversion is often shown in Contact Roles, not as a Contact field \
on the Opportunity. If Add Products asks for a price book, choose the first available price book and continue. \
Upload a file with upload_file() and the absolute attachment path from the test data; do not click a file input, \
because that opens the operating-system file dialog. Do not invent a field value that the step and test data do not give. \
If an unrelated Salesforce feedback survey covers the control this step needs, close that survey and continue. \
Do not leave a Salesforce edit form unsaved when this step says Save. After the named fields are set, click Save \
and wait for the detail page. If the form is still open after you act, the engine will complete the remaining \
Lightning fields named in this step and click Save, and will pass the step only when the saved page shows the expected result.

Report (finish with the result schema):
- status "passed" only when the step was performed and its expected result, if any, was observed.
- actions_performed: every UI action, in order. elements_used: every element you acted on or verified, with role, \
accessible name, tag, text, key attributes and a unique CSS selector.
- actual_result: concrete facts you observed, not intentions. failure_reason: null when passed.
"""


def outline(task: AgentTask) -> str:
    lines = [f'Test case {task.test_case_id}: "{task.test_case_name}" (suite "{task.suite_name}")',
             f"Application URL: {task.start_url}"]
    if task.preconditions:
        lines.append("Preconditions (already satisfied unless a step says otherwise):")
        lines += [f"- {p}" for p in task.preconditions]
    if task.test_data_notes:
        lines.append("Test data from the plan. Use these values; do not invent others:")
        lines += [f"- {note}" for note in task.test_data_notes]
    if task.setup_steps:
        lines.append("Precondition setup, taken from earlier test cases of this plan. Perform these before the case steps:")
        for step in task.setup_steps:
            lines.append(f"- [{step.step_id}] {step.instruction}")
    lines.append("Steps:")
    for step in task.steps:
        lines.append(f"{step.order}. [{step.step_id}] {step.instruction}")
    if task.expected_results:
        lines.append("Expected results of the whole test case:")
        lines += [f"- {r}" for r in task.expected_results]
    return "\n".join(lines)


def system_extension(task: AgentTask, investigation: str | None = None) -> str:
    text = (
        f"{RULES}\nTest case outline, for orientation only (execute only the step each task gives you):\n"
        f"{outline(task)}"
    )
    if investigation:
        text += f"\n\nFailure investigation (the rules above still apply):\n{investigation}"
    return text


def step_task(
    step: AgentStepInstruction,
    total_steps: int,
    setup: bool = False,
    test_data: list[str] | None = None,
) -> str:
    expected = step.expected_result or "none stated: confirm the action took effect"
    extra = ""
    if test_data:
        extra += (
            "Test data from the plan. Use these values when the step needs them; do not invent others:\n"
            + "\n".join(f"- {item}" for item in test_data)
            + "\n"
        )
    if step.failure_conditions:
        extra += "Failure conditions from the plan:\n" + "\n".join(f"- {item}" for item in step.failure_conditions) + "\n"
    if step.on_failure:
        extra += "On failure: " + " ".join(step.on_failure) + "\n"
    if setup:
        return (
            f"Precondition setup [{step.step_id}]. This step is already written in an earlier test case of the "
            "approved plan. Perform it so this test case can start from the state its preconditions describe. "
            "Do not perform this test case's own steps yet, and do not add steps the plan does not contain:\n"
            f"{step.instruction}\n"
            f"Expected result: {expected}\n"
            f"{extra}"
            "Then finish with the step report."
        )
    return (
        f"Execute step {step.order} of {total_steps} [{step.step_id}] and nothing else:\n"
        f"{step.instruction}\n"
        f"Expected result: {expected}\n"
        f"{extra}"
        "Then finish with the step report."
    )


def verification_task(expected_results: list[str], context: str) -> str:
    items = "\n".join(f"- {r}" for r in expected_results)
    return (
        f"{context}\nDo not perform any action that changes the application. Verify each expected result below "
        "against the current state of the application and report one entry per item in `checks` (expected, "
        "actual, met). Use status \"passed\" only if every item is met.\n"
        f"{items}\n"
        "Then finish with the step report."
    )
