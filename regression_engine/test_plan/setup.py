"""Precondition setup taken from earlier test cases of the same scenario.

Zero Touch sometimes splits one journey into test cases whose preconditions
describe a page that an earlier case established. Each case still runs in a
fresh browser, so those earlier plan steps are executed first as setup. The
steps come from the plan; nothing new is invented. Setup is not part of the
case verdict, and the generated script replays it so the case can run alone.
"""

import re

from regression_engine.models import TestCase, TestPlan, TestStep

SCENARIO = re.compile(r"^(S\d+)-TC", re.IGNORECASE)
# A case opens the application when its first step starts the site. A click step
# that says "navigate to the product detail page" is not an application start.
OPENS_APP = re.compile(
    r"\b(?:open (?:the )?browser|go to https?://|navigate to https?://|open https?://)\b",
    re.IGNORECASE,
)
NOT_A_PAGE_STATE = re.compile(
    r"\b(fresh|cleared|previous test case|previous conversation|guest|no prior|logged in|login|"
    r"new conversation|new session|chat history)\b",
    re.IGNORECASE,
)
FRESH_CHAT = re.compile(
    r"\b(new conversation|fresh conversation|clear(?:ed)? (?:the )?chat|new session|chat history)\b",
    re.IGNORECASE,
)
PAGE_STATE = re.compile(
    r"\b(loaded|displayed|visible|applied|results page|product detail|dropdown|page is)\b",
    re.IGNORECASE,
)


def scenario_key(case_id: str) -> str | None:
    match = SCENARIO.match(case_id)
    return match.group(1).upper() if match else None


def opens_application(case: TestCase) -> bool:
    return bool(case.steps and OPENS_APP.search(case.steps[0].description))


def starts_fresh_chat(case: TestCase) -> bool:
    """A chatbot case that starts its own conversation does not replay the previous case."""
    parts = [*case.preconditions, *(step.description for step in case.steps[:1])]
    return bool(FRESH_CHAT.search("\n".join(parts)))


def needs_page_state(case: TestCase) -> bool:
    for precondition in case.preconditions:
        if NOT_A_PAGE_STATE.search(precondition):
            continue
        if PAGE_STATE.search(precondition):
            return True
    return False


def setup_cases(plan: TestPlan, case: TestCase) -> list[TestCase]:
    """Earlier cases of the same scenario whose steps establish this case's page state."""
    key = scenario_key(case.id)
    if key is None or opens_application(case) or starts_fresh_chat(case) or not needs_page_state(case):
        return []
    earlier = []
    prior = []
    for other in plan.suite_cases or plan.test_cases:
        if other.id == case.id:
            break
        prior.append(other)
        if scenario_key(other.id) == key:
            earlier.append(other)
    if earlier:
        return earlier
    return _records_needed_by(case, prior)


def _records_needed_by(case: TestCase, prior: list[TestCase]) -> list[TestCase]:
    """A later scenario starts in a fresh browser, so rebuild the record its preconditions name."""
    text = " ".join(case.preconditions).lower()
    by_id = {item.id: item for item in prior}
    if "existing account" in text or "test company inc exists" in text:
        wanted = ["S1-TC1", "S1-TC2"]
    elif "lead detail" in text:
        wanted = ["S1-TC1"]
    elif "opportunity detail" in text:
        wanted = ["S1-TC1", "S1-TC2", "S1-TC3"]
    elif "quote detail" in text:
        wanted = ["S1-TC1", "S1-TC2", "S1-TC3", "S1-TC4"]
        if "line item" in text:
            wanted.append("S1-TC5")
    else:
        return []
    return [by_id[case_id] for case_id in wanted if case_id in by_id]


def setup_step_id(case_id: str, step_id: str) -> str:
    return f"SETUP-{case_id}-{step_id}"


def setup_steps(plan: TestPlan, case: TestCase) -> list[tuple[str, TestCase, TestStep]]:
    return [
        (setup_step_id(other.id, step.id), other, step)
        for other in setup_cases(plan, case)
        for step in other.steps
    ]
