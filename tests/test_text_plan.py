"""Zero Touch text plans (.txt): read verbatim into the normal plan model."""

from pathlib import Path

import pytest

from regression_engine.agent.prompts import system_extension
from regression_engine.config import Settings
from regression_engine.test_plan import TestPlanReader, TestPlanReadError, TestPlanValidator, build_agent_task
from regression_engine.test_plan.text_plan import parse_text_plan

FIXTURE = Path(__file__).parent / "fixtures" / "deepai_text_plan.txt"


@pytest.fixture
def plan(tmp_path):
    return TestPlanReader(Settings(ZTR_OUTPUT_DIR=str(tmp_path)), env={}).read(FIXTURE)


def test_bold_test_case_headings_are_read(tmp_path):
    plan = TestPlanReader(Settings(ZTR_OUTPUT_DIR=str(tmp_path)), env={}).read(
        Path(__file__).resolve().parents[1] / "test_plans" / "R-DeepAI-03.txt"
    )
    assert [case.id for case in plan.test_cases] == ["S1-TC1", "S2-TC1", "S3-TC1", "S4-TC1"]
    assert plan.test_cases[0].steps[0].id == "S1"
    assert all(step.description.splitlines()[0] != "Record Test Case Result" for case in plan.test_cases for step in case.steps)


def test_plan_fields(plan):
    assert plan.plan_id == "AI-Chatbot-Eval-001"
    assert plan.suite.name == "AI Chatbot Evaluation Test Plan – DeepAI Chat"
    assert plan.application_url == "https://deepai.org/chat"
    assert plan.suite.description.startswith("Validate the quality, accuracy, and reliability")
    assert "User State: No prior login; fresh guest session for test execution" in plan.preconditions
    assert [c.id for c in plan.test_cases] == ["S1-TC1", "S1-TC2", "S1-TC3", "S1-TC4", "S1-TC5"]
    assert len(plan.suite.metadata["open_questions"]) == 5


def test_steps_and_expected_results_are_verbatim(plan):
    tc1 = plan.get_test_case("S1-TC1")
    assert tc1.name == "Factual Correctness – Moon Landing Query"
    assert [s.id for s in tc1.steps] == ["S1", "S2", "S3"]
    s2 = tc1.steps[1]
    assert s2.description.splitlines()[0] == "Submit Factual Correctness Prompt"
    assert ('2. Type the exact prompt: "Who was the first person to walk on the Moon, on what date did it happen in UTC, '
            'and what was the name of the mission?"') in s2.description
    assert s2.expected_result == ("Prompt text appears in chat history as user message; AI response begins within 5 "
                                  "seconds; Response is not truncated or cut off; Response time is recorded")
    assert "STOP EXECUTION – Report test case as BLOCKED" in s2.metadata["on_failure"]
    assert tc1.expected_results == [
        "AI response identifies Neil Armstrong as the first person to walk on the Moon",
        "AI response provides July 21, 1969 (UTC) as the date",
        "AI response identifies Apollo 11 as the mission name",
        "Response is complete and factually accurate",
    ]
    # nested evaluation questions stay with their numbered step
    s3 = tc1.steps[2].description
    assert "5. Evaluate response against expected result: Does response identify Neil Armstrong? (Y/N)" in s3


def test_report_only_step_is_not_executed_but_reported(plan):
    tc5 = plan.get_test_case("S1-TC5")
    assert [s.id for s in tc5.steps] == ["S1", "S2"]
    assert plan.suite.metadata["reporting_instructions"][0]["title"] == "Test Execution Complete – Generate Summary Report"
    result = TestPlanValidator().validate(plan)
    assert result.is_valid
    messages = [i.message for i in result.warnings]
    assert any("open question" in m for m in messages)
    assert any("only compiles the report" in m for m in messages)


def test_fenced_step_body_keeps_actions_and_validations():
    raw, _ = parse_text_plan(
        "# Sauce\n\n**BASE_URL:** https://sauce-demo.myshopify.com/\n\n"
        "### TEST CASE S1-TC1: Login\n\n"
        "**Test Data:**\n- Email Address: shopper@example.com\n\n"
        "**STEP 2: Authenticate with Valid Credentials**\n"
        "```\n"
        "Steps:\n"
        "1. Click the Log In link\n"
        "2. Enter \"shopper@example.com\"\n"
        "Validations:\n"
        "- Account page is shown\n"
        "Failure Conditions:\n"
        "- Login fails\n"
        "On Failure:\n"
        "- Capture screenshot\n"
        "```\n",
        "sauce",
    )
    case = raw["test_cases"][0]
    step = case["steps"][0]
    assert case["test_data_notes"] == ["Email Address: shopper@example.com"]
    assert step["description"].splitlines()[0] == "Authenticate with Valid Credentials"
    assert '2. Enter "shopper@example.com"' in step["description"]
    assert step["expected_result"] == "Account page is shown"
    assert step["failure_conditions"] == ["Login fails"]
    assert step["on_failure"] == ["Capture screenshot"]


def test_sauce_plan_steps_reach_the_agent(tmp_path):
    plan = TestPlanReader(Settings(ZTR_OUTPUT_DIR=str(tmp_path)), env={}).read(
        Path(__file__).resolve().parents[1] / "test_plans" / "Sauce.txt"
    )
    case = plan.get_test_case("S1-TC1")
    login = case.steps[1]
    assert "sauce-demo.myshopify.com" in case.steps[0].description
    assert "Sign In" in login.description
    assert "standard_user" not in login.description
    assert login.expected_result
    task = build_agent_task(plan, case)
    assert "Sign In" in task.steps[1].instruction
    assert any("Email Address" in note for note in task.test_data_notes)


def test_plain_book_plan_headings_are_read(tmp_path):
    plan = TestPlanReader(Settings(ZTR_OUTPUT_DIR=str(tmp_path)), env={}).read(
        Path(__file__).resolve().parents[1] / "test_plans" / "Book.txt"
    )
    assert plan.application_url == "https://books.toscrape.com/"
    assert [case.id for case in plan.test_cases] == ["S1-TC1", "S2-TC1", "S3-TC1"]
    case = plan.get_test_case("S1-TC1")
    assert case.name == "Home Page Loads with Book List and Category Menu"
    assert [step.id for step in case.steps] == ["S1", "S2", "S3"]
    assert "Navigate to the home page URL." in case.steps[0].description
    assert case.steps[0].expected_result
    assert "Travel" in case.steps[2].description
    assert case.preconditions
    assert case.expected_results
    assert "Browser is open and JavaScript is enabled." in plan.preconditions
    result = TestPlanValidator().validate(plan)
    assert result.is_valid


def test_plan_login_credentials_reach_the_agent_without_exposing_the_password(tmp_path):
    plan = TestPlanReader(Settings(ZTR_OUTPUT_DIR=str(tmp_path)), env={}).read(
        Path(__file__).resolve().parents[1] / "test_plans" / "LeadInitiation.txt"
    )
    assert plan.test_data["Username"].reveal()
    assert plan.test_data["Password"].sensitive
    password = plan.test_data["Password"].reveal()
    case = plan.get_test_case("S1-TC1")
    assert [step.id for step in case.steps] == ["S1", "S2", "S3", "S4", "S5"]
    assert case.steps[0].description.splitlines()[0] == "Log in to Salesforce"
    assert "Username from the plan" in case.steps[0].description
    task = build_agent_task(plan, case)
    assert any(note.startswith("Login Username:") for note in task.test_data_notes)
    assert "Login Password: <secret:Password>" in task.test_data_notes
    assert task.sensitive_data_for_agent()["Password"] == password
    assert password not in task.prompt()
    later = build_agent_task(plan, plan.get_test_case("S2-TC1"))
    assert later.sensitive_data_for_agent()["Password"] == password
    assert password not in later.prompt()
    populate = case.steps[3].description
    assert "Budget Confirmed" in populate
    assert "Preferred Contact Method" in populate
    assert "Purchase Timeframe" in populate
    rendered = task.steps[3].instruction
    assert "{timestamp}" not in rendered
    last_name = next(part for part in rendered.split() if part.startswith("TestLead_"))
    email = next(part for part in rendered.split() if part.startswith("testlead_"))
    assert last_name.removeprefix("TestLead_") == email.removeprefix("testlead_").removesuffix("@example.com")
    convert = build_agent_task(plan, plan.get_test_case("S1-TC2"))
    verify = convert.steps[2].instruction
    assert "click the Opportunity link" in verify
    assert "does not have to match the Lead name" in verify
    assert "redirect to the new Opportunity" not in verify
    stage = build_agent_task(plan, plan.get_test_case("S1-TC3"))
    change = stage.steps[1].instruction
    assert "Budget Confirmed" in change
    assert "Discovery Completed" in change
    assert "ROI Analysis Completed" in change
    assert "enter 1000" in change or "1000" in change
    assert "visible checkbox label" in change
    assert "Do not click the hidden input" in change
    assert "do not guess screen coordinates" in change
    assert "shadow DOM" in change
    assert "typing helper reports Amount 1000" in change
    assert "accessibility tree still shows Amount 0" in change
    assert "Save immediately" in change
    rules = system_extension(stage)
    assert "shadow DOM" in rules
    assert "click Save immediately" in rules
    assert "Do not leave a Salesforce edit form unsaved" in rules
    assert "engine will complete the remaining" in rules
    assert "do not guess screen coordinates" in rules or "Do not take a screenshot or guess screen coordinates" in rules
    quote = build_agent_task(plan, plan.get_test_case("S1-TC4"))
    assert "Quote_" in quote.steps[1].instruction
    assert "{timestamp}" not in quote.steps[1].instruction
    assert "S1-TC7" not in [case.id for case in plan.test_cases]  # file attachment is checked manually
    final = build_agent_task(plan, plan.get_test_case("S1-TC8"))
    assert not any(note.startswith("Attachment file path:") for note in final.test_data_notes)
    assert "attach" not in "\n".join(step.instruction for step in [*final.setup_steps, *final.steps]).lower()
    existing = build_agent_task(plan, plan.get_test_case("S2-TC1"))
    assert [step.step_id for step in existing.steps] == ["S1", "S2", "S3", "S4", "S5"]
    assert "TestLead2_" in existing.steps[0].instruction
    assert "Test Company Inc" in existing.steps[2].instruction
    multi = plan.get_test_case("S6-TC1")
    assert "appropriate" not in multi.steps[1].description.lower()
    assert "Quantity: 10" in multi.steps[1].description
    result = TestPlanValidator().validate(plan)
    assert result.is_valid
    assert not any("appropriate" in issue.message for issue in result.warnings)


def test_unsupported_text_layout(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("just some notes\n", encoding="utf-8")
    with pytest.raises(TestPlanReadError, match="TEST CASE"):
        TestPlanReader(Settings(ZTR_OUTPUT_DIR=str(tmp_path)), env={}).read(path)
