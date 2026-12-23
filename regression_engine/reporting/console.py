"""Terminal transcript of an AI browser execution.

Each step prints the evidence needed to see where the approach failed:
the expected result, what the agent did, the checks, and the failure reason.
"""

from __future__ import annotations

from regression_engine.models import Status, StepResult, TestCaseResult

CHECK_MARK = {True: "met", False: "NOT MET", None: "unverified"}


def print_step_update(case: TestCaseResult, step: StepResult) -> None:
    """Print one step as it starts, finishes, or is skipped."""
    label = f"[{step.status.value.upper():7}] {step.step_id}"
    if step.status == Status.RUNNING:
        _emit(f"  {label}  {step.description}")
        if step.expected_result:
            _emit(f"            expected: {step.expected_result}")
        return

    detail = f" ({step.duration_ms / 1000:.1f}s)" if step.duration_ms else ""
    _emit(f"  {label}{detail}")
    if step.status == Status.SKIPPED:
        if step.error:
            _emit(f"            reason: {step.error}")
        return

    if step.expected_result:
        _emit(f"            expected: {step.expected_result}")
    if step.actual_result:
        _emit(f"            actual: {step.actual_result}")
    if step.url_after or step.page_title:
        _emit(f"            page: {step.page_title or 'untitled'} ({step.url_after or step.url_before or 'unknown URL'})")
    if step.executed_by or step.agent_status or step.agent_turns:
        agent = f"agent {step.agent_status or 'n/a'}, {step.agent_turns} turn(s)" if step.agent_turns or step.agent_status else ""
        by = step.executed_by.value if step.executed_by else "unknown"
        _emit(f"            executed by: {by}" + (f"; {agent}" if agent else ""))

    for action in step.actions:
        target = f" {action.target}" if action.target else ""
        value = f" = {action.value}" if action.value else ""
        outcome = f" -> {action.outcome}" if action.outcome else ""
        _emit(f"            action {action.sequence}: {action.action}{target}{value}{outcome}")

    for check in step.checks:
        mark = CHECK_MARK[check.met]
        actual = f": {check.actual}" if check.actual else ""
        _emit(f"            check [{mark}] ({check.method}) {check.expected}{actual}")

    for cell in step.agent_cells:
        _emit(f"            agent turn {cell.index}:")
        _emit_block(cell.code, "              | ")
        if cell.output:
            _emit("            agent output:")
            _emit_block(cell.output, "              | ")

    for event in step.page_events:
        _emit(f"            page event: {event}")
    for shot in step.screenshots:
        _emit(f"            screenshot: {shot}")
    if step.dom_snapshot:
        _emit(f"            dom: {step.dom_snapshot}")

    if step.error:
        _emit(f"            reason: {step.error}")
    if step.status in (Status.FAILED, Status.ERROR):
        _emit(f"            FAILED HERE: {case.test_case_id} step {step.step_id}")
        if step.error:
            _emit(f"            why: {step.error}")
        elif step.actual_result:
            _emit(f"            why: {step.actual_result}")


def print_ai_result(result: TestCaseResult) -> None:
    """Print the case-level verdict after AI execution, including unmet expected results."""
    for check in result.expected_results:
        mark = CHECK_MARK[check.met]
        actual = f": {check.actual}" if check.actual else ""
        _emit(f"  expected [{mark}] {check.expected}{actual}")
    if result.error:
        _emit(f"  error: {result.error}")
    if result.status in (Status.FAILED, Status.ERROR):
        problem = _case_problem(result)
        _emit(f"  AI execution failed here: {problem}")
    if result.artifacts_dir:
        _emit(f"  records: {result.artifacts_dir}")
    if result.usage:
        requests = result.usage.get("requests")
        if requests is not None:
            _emit(f"  model requests: {requests}")


def _case_problem(result: TestCaseResult) -> str:
    setup = next((s for s in result.setup_step_results if s.status not in (Status.PASSED, Status.SKIPPED)), None)
    step = next((s for s in result.step_results if s.status not in (Status.PASSED, Status.SKIPPED)), None)
    unmet = next((c for c in result.expected_results if c.met is False), None)
    if setup:
        return f"setup {setup.step_id} {setup.status.value}: {setup.error or setup.actual_result or 'no details'}"
    if step:
        return f"step {step.step_id} {step.status.value}: {step.error or step.actual_result or 'no details'}"
    if unmet:
        return f"expected result not met: {unmet.expected} (actual: {unmet.actual})"
    return result.error or "no details"


def _emit(text: str) -> None:
    print(text, flush=True)


def _emit_block(text: str, prefix: str) -> None:
    for line in text.splitlines() or [""]:
        _emit(f"{prefix}{line}")
