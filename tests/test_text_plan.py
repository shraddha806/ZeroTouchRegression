"""Zero Touch text plans (.txt): read verbatim into the normal plan model."""

from pathlib import Path

import pytest

from regression_engine.config import Settings
from regression_engine.test_plan import TestPlanReader, TestPlanReadError, TestPlanValidator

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


def test_unsupported_text_layout(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("just some notes\n", encoding="utf-8")
    with pytest.raises(TestPlanReadError, match="TEST CASE"):
        TestPlanReader(Settings(ZTR_OUTPUT_DIR=str(tmp_path)), env={}).read(path)
