"""End-to-end tests of the AI browser agent against the local demo app.

These launch a real Chromium (Playwright) and run Browser Use's real agent
loop; only the LLM is replaced by the scripted model.
"""

import asyncio
import json
from pathlib import Path

import pytest

from regression_engine.agent import AIBrowserAgent
from regression_engine.config import Settings
from regression_engine.models import ExecutedBy, LocatorMap, LocatorStrategy, Status
from regression_engine.test_plan import TestPlanReader
from tests.demo_app.server import start_server
from tests.scripted_model import ScriptedTester, StepScript

pytestmark = pytest.mark.browser

DEMO_PLAN = Path(__file__).parent / "demo_app" / "demo_plan.json"
PASSWORD = "Secr3t!pass"


@pytest.fixture(scope="module")
def app_url():
    server = start_server()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def make_settings(tmp_path: Path, **overrides) -> Settings:
    values = {"ZTR_OUTPUT_DIR": str(tmp_path), "ZTR_HEADLESS": True, "ZTR_STEP_TIMEOUT_S": 60, **overrides}
    return Settings(**values)


def load_demo(settings: Settings, app_url: str, password: str = PASSWORD):
    plan = TestPlanReader(settings, env={"DEMO_PASSWORD": password}).read(DEMO_PLAN)
    plan = plan.model_copy(update={"application_url": app_url})
    return plan, plan.test_cases[0]


def execute(settings: Settings, tester: ScriptedTester, plan, case):
    agent = AIBrowserAgent(settings, tester.model(), run_id="test-run")
    return asyncio.run(agent.execute(plan, case))


def test_executes_complete_test_case(tmp_path, app_url):
    settings = make_settings(tmp_path)
    plan, case = load_demo(settings, app_url)
    tester = ScriptedTester()

    result = execute(settings, tester, plan, case)

    assert result.status == Status.PASSED, result.model_dump_json(indent=2)
    steps = {s.step_id: s for s in result.step_results}
    assert all(s.status == Status.PASSED for s in steps.values())

    assert steps["S1"].executed_by == ExecutedBy.ENGINE and steps["S1"].url_after.endswith("/login.html")
    assert steps["S4"].url_after.endswith("/profile.html")
    assert steps["S11"].url_after.endswith("/help.html")
    assert steps["S12"].checks[-1].method == "text_check" and steps["S12"].checks[-1].met

    assert steps["S5"].actions[0].action == "select" and steps["S5"].elements[0].css_selector == "#country"
    assert steps["S2"].agent_cells and "type_text('alice')" in steps["S2"].agent_cells[0].code
    assert any("confirm dialog opened" in e for e in steps["S10"].page_events)
    assert any("navigated:" in e and "profile.html" in e for e in steps["S4"].page_events)
    assert result.expected_results and result.expected_results[0].met is True

    case_dir = Path(result.artifacts_dir)
    for step in steps.values():
        assert step.screenshots, f"{step.step_id} has no screenshot"
        assert (case_dir / step.screenshots[0]).is_file()

    record = (case_dir / "execution.json").read_text(encoding="utf-8")
    assert PASSWORD not in record
    assert json.loads(record)["status"] == "passed"

    assert len(tester.tasks_seen) == 11 + 1  # S2..S12 by the agent, S1 by Playwright, plus case verification
    assert all(PASSWORD not in t for t in tester.tasks_seen)
    assert any("<secret:password>" in t for t in tester.tasks_seen)


def test_captures_locators_for_every_element_used(tmp_path, app_url):
    settings = make_settings(tmp_path)
    plan, case = load_demo(settings, app_url)

    result = execute(settings, ScriptedTester(), plan, case)

    assert result.status == Status.PASSED
    case_dir = Path(result.artifacts_dir)
    raw = (case_dir / result.locators_file).read_text(encoding="utf-8")
    locator_map = LocatorMap.model_validate_json(raw)
    steps = {s.step_id: s for s in locator_map.steps}
    assert list(steps) == [f"S{i}" for i in range(1, 13)]
    assert all(s.status == "passed" for s in steps.values())

    def only(step_id):
        interactions = steps[step_id].interactions
        assert len(interactions) == 1, (step_id, interactions)
        element = locator_map.elements[interactions[0].element_ref]
        return interactions[0], element, element.recommended.playwright_python

    assert steps["S1"].interactions == [] and steps["S1"].url_after.endswith("/login.html")
    interaction, element, expression = only("S2")
    assert interaction.action == "fill" and steps["S2"].value_template == "{{username}}"
    assert expression == 'page.get_by_role("textbox", name="Username", exact=True)'
    assert element.recommended.verified_by == "playwright" and element.recommended.unique and not element.needs_review
    assert [c.strategy for c in element.locators][:3] == [LocatorStrategy.ROLE, LocatorStrategy.LABEL, LocatorStrategy.PLACEHOLDER]

    interaction, element, expression = only("S3")
    assert interaction.action == "fill" and steps["S3"].value_template == "{{password}}"
    assert expression == 'page.get_by_role("textbox", name="Password", exact=True)'
    assert element.descriptor.sensitive and element.descriptor.value_present is True

    interaction, element, expression = only("S4")
    assert interaction.action == "click" and interaction.details.get("submits_form")
    assert expression == 'page.get_by_role("button", name="Sign in", exact=True)'
    assert any(c.strategy == LocatorStrategy.TEST_ID for c in element.locators)

    interaction, _, expression = only("S5")
    assert interaction.action == "select" and interaction.details["selected_option"]["text"] == "Germany"
    assert expression == 'page.get_by_role("combobox", name="Country", exact=True)'
    interaction, _, expression = only("S6")
    assert interaction.action == "check" and interaction.trusted
    assert expression == 'page.get_by_role("checkbox", name="Subscribe to newsletter", exact=True)'
    interaction, _, expression = only("S7")
    assert interaction.action == "check" and expression == 'page.get_by_role("radio", name="Pro", exact=True)'
    for step_id, name in (("S8", "Save"), ("S9", "Confirm"), ("S10", "Delete account")):
        interaction, _, expression = only(step_id)
        assert interaction.action == "click" and expression == f'page.get_by_role("button", name="{name}", exact=True)'
    _, element, expression = only("S11")
    assert expression == 'page.get_by_role("link", name="Help", exact=True)'
    interaction, element, expression = only("S12")
    assert interaction.action == "verify" and interaction.source == "agent_reported"
    assert expression == 'page.get_by_role("heading", name="Help center", exact=True)'

    by_step = {s.step_id: s for s in result.step_results}
    assert by_step["S5"].element_refs == [steps["S5"].interactions[0].element_ref]
    for step_id in steps:
        snapshot = case_dir / by_step[step_id].dom_snapshot
        assert snapshot.is_file() and steps[step_id].dom_snapshot == by_step[step_id].dom_snapshot
    login = json.loads((case_dir / by_step["S3"].dom_snapshot).read_text(encoding="utf-8"))
    assert any(e["role"] == "button" and e["accessible_name"] == "Sign in" for e in login["interactive_elements"])

    captured = [raw] + [p.read_text(encoding="utf-8") for p in (case_dir / "dom").glob("*.json")]
    for text in captured:
        assert PASSWORD not in text
        assert "alice" not in text  # field contents are never captured


def test_failed_step_skips_remaining_steps(tmp_path, app_url):
    settings = make_settings(tmp_path)
    plan, case = load_demo(settings, app_url, password="wrong-password")

    result = execute(settings, ScriptedTester(), plan, case)

    steps = {s.step_id: s for s in result.step_results}
    assert result.status == Status.FAILED
    assert steps["S4"].status == Status.FAILED
    assert "Invalid username or password" in steps["S4"].actual_result
    assert any("failure_full" in shot for shot in steps["S4"].screenshots)
    assert all(steps[f"S{i}"].status == Status.SKIPPED for i in range(5, 13))
    assert "S4 failed" in steps["S5"].error


def test_agent_action_limit_is_enforced(tmp_path, app_url):
    settings = make_settings(tmp_path, ZTR_MAX_AGENT_STEPS=3)
    plan, case = load_demo(settings, app_url)
    tester = ScriptedTester(never_finish=True)

    result = execute(settings, tester, plan, case)

    steps = {s.step_id: s for s in result.step_results}
    assert steps["S2"].status in (Status.ERROR, Status.FAILED)
    assert steps["S2"].agent_turns <= 4
    assert all(steps[f"S{i}"].status == Status.SKIPPED for i in range(3, 13))
    assert result.status in (Status.ERROR, Status.FAILED)


def test_step_time_limit_is_enforced(tmp_path, app_url):
    settings = make_settings(tmp_path, ZTR_STEP_TIMEOUT_S=8)
    plan, case = load_demo(settings, app_url)
    scripts = dict(ScriptedTester().scripts)
    scripts["S2"] = StepScript("fill", "Username field", "#username", "import time\ntime.sleep(40)\n'done'", "done")

    result = execute(settings, ScriptedTester(scripts=scripts), plan, case)

    s2 = result.step_results[1]
    assert s2.status in (Status.ERROR, Status.FAILED)
    assert s2.duration_ms < 8_000 + 60_000
    assert result.step_results[2].status == Status.SKIPPED


def test_unreachable_application_is_an_error(tmp_path):
    settings = make_settings(tmp_path, ZTR_NAVIGATION_TIMEOUT_MS=5000)
    plan, case = load_demo(settings, "http://127.0.0.1:9")

    result = execute(settings, ScriptedTester(), plan, case)

    assert result.status == Status.ERROR
    assert "Navigation to http://127.0.0.1:9" in result.error
    assert all(s.status == Status.SKIPPED for s in result.step_results)
