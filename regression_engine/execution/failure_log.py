"""Structured failure tracking for Playwright script runs.

When a script does not PASS, the runner writes a per-case `failure.json` next
to the other artifacts and appends one line to the run-level
`failures.jsonl`. Passed cases do not create failure records.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from regression_engine.models import ScriptCaseResult, ScriptRunStatus
from regression_engine.utils import utc_now, write_json


def failure_record(result: ScriptCaseResult) -> dict[str, Any] | None:
    """Build a failure track dict, or None when the case passed."""
    if result.status == ScriptRunStatus.PASSED:
        return None
    failed_steps = [
        {
            "step_id": s.step_id,
            "description": s.description,
            "status": s.status.value,
            "expected_results": s.expected_results,
            "actual_result": s.actual_result,
            "error": s.error,
            "screenshot": s.screenshot,
            "url_after": s.url_after,
            "ai_status": s.ai_status,
            "ai_actual_result": s.ai_actual_result,
        }
        for s in result.steps
        if s.status.value in ("FAILED", "ERROR")
    ]
    assertion_failures = [
        {
            "step_id": f.step_id,
            "expected_results": f.expected_results,
            "message": f.message,
            "details": f.details,
        }
        for f in result.assertion_failures
    ]
    return {
        "recorded_at": utc_now().isoformat(),
        "run_id": result.run_id,
        "plan_id": result.plan_id,
        "test_case_id": result.test_case_id,
        "test_case_name": result.test_case_name,
        "status": result.status.value,
        "reason": result.reason,
        "script": result.script,
        "script_version": result.script_version,
        "generator_version": result.generator_version,
        "duration_ms": result.duration_ms,
        "script_duration_ms": result.script_duration_ms,
        "app_url": result.app_url,
        "browser": result.browser,
        "headless": result.headless,
        "artifacts_dir": result.artifacts_dir,
        "log_file": result.log_file,
        "result_file": result.result_file,
        "junit_file": result.junit_file,
        "screenshots": result.screenshots,
        "trace": result.trace,
        "failed_steps": failed_steps,
        "assertion_failures": assertion_failures,
        "warnings": result.warnings,
        "reproduction": result.reproduction.model_dump(mode="json") if result.reproduction else None,
    }


def write_case_failure(result: ScriptCaseResult) -> Path | None:
    """Write `failure.json` under the case artifacts dir when the case did not pass."""
    record = failure_record(result)
    if record is None:
        return None
    artifacts = Path(result.artifacts_dir) if result.artifacts_dir else None
    if artifacts is None:
        return None
    artifacts.mkdir(parents=True, exist_ok=True)
    path = artifacts / "failure.json"
    write_json(path, record)
    return path


def append_run_failure(run_dir: Path, result: ScriptCaseResult) -> Path | None:
    """Append one JSON line to `<run_dir>/failures.jsonl` for non-passing cases."""
    record = failure_record(result)
    if record is None:
        return None
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / "failures.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path
