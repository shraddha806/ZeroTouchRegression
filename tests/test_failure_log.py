"""Structured failure tracks for script runs."""

from pathlib import Path

from regression_engine.execution.failure_log import append_run_failure, failure_record, write_case_failure
from regression_engine.models import ReproductionCheck, ScriptCaseResult, ScriptRunStatus
from regression_engine.utils import utc_now


def _result(tmp_path: Path, status: ScriptRunStatus) -> ScriptCaseResult:
    artifacts = tmp_path / "case"
    artifacts.mkdir()
    return ScriptCaseResult(
        run_id="run-1",
        plan_id="PLAN",
        test_case_id="TC1",
        test_case_name="Demo",
        status=status,
        started_at=utc_now(),
        reason="assertion failed at S1: title missing" if status != ScriptRunStatus.PASSED else None,
        artifacts_dir=str(artifacts),
        reproduction=ReproductionCheck(summary="x"),
    )


def test_passed_cases_have_no_failure_record(tmp_path):
    result = _result(tmp_path, ScriptRunStatus.PASSED)
    assert failure_record(result) is None
    assert write_case_failure(result) is None
    assert append_run_failure(tmp_path / "run", result) is None


def test_failed_case_writes_failure_json_and_jsonl(tmp_path):
    result = _result(tmp_path, ScriptRunStatus.FAILED)
    path = write_case_failure(result)
    assert path is not None and path.name == "failure.json"
    data = path.read_text(encoding="utf-8")
    assert "assertion failed at S1" in data
    assert '"status": "FAILED"' in data

    jsonl = append_run_failure(tmp_path / "run", result)
    assert jsonl is not None and jsonl.name == "failures.jsonl"
    lines = jsonl.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert "TC1" in lines[0]
