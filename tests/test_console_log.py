"""Terminal transcript of AI execution steps."""

from datetime import datetime, timezone

from regression_engine.models import (
    ActionRecord,
    AgentCell,
    ExecutedBy,
    ExpectationCheck,
    Status,
    StepResult,
    TestCaseResult,
)
from regression_engine.reporting.console import print_ai_result, print_step_update


def _case() -> TestCaseResult:
    return TestCaseResult(
        run_id="run-1",
        plan_id="plan",
        test_case_id="S1-TC1",
        name="Example",
        started_at=datetime.now(timezone.utc),
        artifacts_dir="output/runs/run-1/S1-TC1",
    )


def test_failed_step_prints_evidence(capsys):
    step = StepResult(
        step_id="S3",
        description="Wait for the AI response",
        status=Status.FAILED,
        executed_by=ExecutedBy.AGENT,
        expected_result="The response is complete.",
        actual_result="The page still showed Reviewing.",
        duration_ms=10800,
        url_after="https://deepai.org/chat",
        page_title="AI Chat",
        agent_status="completed",
        agent_turns=2,
        actions=[ActionRecord(sequence=1, action="wait", target="response", outcome="still reviewing")],
        checks=[ExpectationCheck(expected="response complete", actual="Reviewing", met=False, method="agent")],
        agent_cells=[AgentCell(index=1, code="print(page_info())", output="Reviewing")],
        page_events=["dialog opened"],
        screenshots=["screenshots/03_S3_failure_full.png"],
        error="The expected result was not observed.",
    )
    print_step_update(_case(), step)
    out = capsys.readouterr().out
    assert "[FAILED ] S3" in out
    assert "expected: The response is complete." in out
    assert "actual: The page still showed Reviewing." in out
    assert "check [NOT MET]" in out
    assert "agent turn 1:" in out
    assert "print(page_info())" in out
    assert "Reviewing" in out
    assert "FAILED HERE: S1-TC1 step S3" in out
    assert "why: The expected result was not observed." in out


def test_failed_case_prints_where_execution_stopped(capsys):
    result = _case()
    result.status = Status.ERROR
    result.error = "Out of Browser Use credits (402)"
    result.step_results = [
        StepResult(step_id="S1", status=Status.PASSED),
        StepResult(step_id="S3", status=Status.ERROR, error="Out of Browser Use credits (402)"),
    ]
    result.expected_results = [ExpectationCheck(expected="answer is shown", actual="not verified", met=None)]
    print_ai_result(result)
    out = capsys.readouterr().out
    assert "expected [unverified] answer is shown" in out
    assert "AI execution failed here: step S3 error: Out of Browser Use credits (402)" in out
