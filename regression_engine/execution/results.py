"""Interpretation of what a script execution produced.

Inputs: the JSON results the script's runtime writes (per-step status,
errors, screenshots, browser log), pytest's JUnit XML and exit code, and
the AI execution record the script was generated from.

Classification of a test case:

- PASSED  the script's results say passed and pytest agrees;
- FAILED  an assertion failed: the application did not show an expected result;
- BLOCKED the script stopped before starting a browser because test data was missing;
- ERROR   anything else: an action could not be performed (element not
          found, navigation timeout), the browser could not start, the script
          crashed or timed out, produced no results, or pytest disagreed.
"""

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from regression_engine.models import (
    AssertionFailure,
    ScriptRunStatus,
    ScriptStepResult,
    ScriptStepStatus,
    StepResult,
    TestCaseResult,
)
from regression_engine.execution.process import ProcessOutcome

STEP_STATUS = {
    "passed": ScriptStepStatus.PASSED,
    "failed": ScriptStepStatus.FAILED,
    "error": ScriptStepStatus.ERROR,
    "skipped": ScriptStepStatus.NOT_RUN,
}
OBSERVED = re.compile(r"^\s*(Actual value|Received(?: string| value)?|Error)\s*:\s*(.+)$", re.MULTILINE)
LOG_TAIL_LINES = 15


@dataclass
class JunitOutcome:
    outcome: str | None
    message: str | None = None


@dataclass
class Classification:
    status: ScriptRunStatus
    reason: str | None


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def read_junit(path: Path) -> JunitOutcome:
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return JunitOutcome(None)
    outcome = None
    for case in root.iter("testcase"):
        for tag, name in (("error", "error"), ("failure", "failed"), ("skipped", "skipped")):
            node = case.find(tag)
            if node is not None:
                return JunitOutcome(name, (node.get("message") or node.text or "").strip() or None)
        outcome = "passed"
    return JunitOutcome(outcome)


def load_source_execution(path: str | None) -> TestCaseResult | None:
    if not path:
        return None
    try:
        return TestCaseResult.model_validate_json(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def log_tail(path: Path) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        return ""
    return "\n".join(lines[-LOG_TAIL_LINES:])


def split_assertion(error: str) -> tuple[str, str | None]:
    """The assertion message (the expected result it checks) and Playwright's details."""
    text = error.removeprefix("AssertionError:").strip()
    message, _, details = text.partition("\n")
    return message.strip(), details.strip() or None


def observed(details: str | None) -> str | None:
    if not details:
        return None
    match = OBSERVED.search(details)
    return f"{match.group(1)}: {match.group(2).strip()}" if match else details.splitlines()[0].strip()


def actual_result(entry: dict[str, Any], status: ScriptStepStatus) -> str:
    expected = entry.get("expected_results") or []
    error = entry.get("error") or ""
    if status == ScriptStepStatus.PASSED:
        if expected:
            return "Confirmed by the step's assertions: " + "; ".join(expected)
        return "Step actions completed"
    if status == ScriptStepStatus.FAILED:
        message, details = split_assertion(error)
        seen = observed(details)
        return f"Not met: {message}" + (f" ({seen})" if seen else "")
    if status == ScriptStepStatus.ERROR:
        return "Could not be completed: " + (error.splitlines()[0] if error else "unknown error")
    return "Not run: an earlier step did not pass"


def _parse_time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def build_steps(raw: dict[str, Any], source: TestCaseResult | None) -> tuple[list[ScriptStepResult], list[AssertionFailure]]:
    ai_steps: dict[str, StepResult] = (
        {s.step_id: s for s in [*source.setup_step_results, *source.step_results]} if source else {}
    )
    steps, failures = [], []
    for entry in raw.get("steps") or []:
        status = STEP_STATUS.get(entry.get("status"), ScriptStepStatus.ERROR)
        ai = ai_steps.get(entry.get("step_id"))
        step = ScriptStepResult(
            step_id=str(entry.get("step_id")),
            description=entry.get("description") or "",
            expected_results=entry.get("expected_results") or [],
            status=status,
            actual_result=actual_result(entry, status),
            started_at=_parse_time(entry.get("started_at")),
            duration_ms=entry.get("duration_ms") or 0,
            url_after=entry.get("url"),
            error=entry.get("error"),
            screenshot=entry.get("screenshot"),
            browser_log=entry.get("browser_log") or [],
            dom_snapshot=entry.get("dom"),
            ai_status=ai.status.value if ai else None,
            ai_actual_result=ai.actual_result if ai else None,
            ai_duration_ms=ai.duration_ms if ai else None,
            reproduced=None if status == ScriptStepStatus.NOT_RUN else status == ScriptStepStatus.PASSED,
        )
        steps.append(step)
        if status == ScriptStepStatus.FAILED:
            message, details = split_assertion(step.error or "")
            failures.append(AssertionFailure(step_id=step.step_id, expected_results=step.expected_results,
                                             message=message, details=details))
    return steps, failures


def classify(raw: dict[str, Any] | None, process: ProcessOutcome, junit: JunitOutcome, log_file: Path,
             timeout_s: int) -> Classification:
    if process.timed_out:
        return Classification(ScriptRunStatus.ERROR, f"the script did not finish within {timeout_s}s and was stopped")
    if raw is None:
        detail = junit.message or log_tail(log_file) or "no output"
        return Classification(ScriptRunStatus.ERROR, f"the script produced no results (pytest: {process.exit_meaning}): {detail}")
    status = raw.get("status")
    failed = next((s for s in raw.get("steps") or [] if s.get("status") in ("failed", "error")), None)
    if status == "passed":
        if process.exit_code == 0 and junit.outcome in ("passed", None):
            return Classification(ScriptRunStatus.PASSED, None)
        return Classification(ScriptRunStatus.ERROR, f"the script reported success but pytest did not "
                                                     f"({process.exit_meaning}): {junit.message or log_tail(log_file)}")
    if status == "failed" and failed:
        message, _ = split_assertion(failed.get("error") or "")
        return Classification(ScriptRunStatus.FAILED, f"assertion failed at {failed['step_id']}: {message}")
    if status == "error" and raw.get("missing_test_data"):
        return Classification(ScriptRunStatus.BLOCKED, raw.get("error"))
    if failed:
        first = (failed.get("error") or "unknown error").splitlines()[0]
        return Classification(ScriptRunStatus.ERROR, f"{failed['step_id']} could not be completed: {first}")
    return Classification(ScriptRunStatus.ERROR, raw.get("error") or f"the script ended with status {status!r}")
