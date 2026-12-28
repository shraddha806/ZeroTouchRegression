"""Main execution controller: the complete workflow, end to end, against the demo app.

The LLM is the scripted model (`tests/scripted_model.py`); everything else
is real: Browser Use agent loop, DOM capture, locators, script generation,
pytest + Playwright execution, recovery.
"""

import asyncio
import json
import os
from pathlib import Path

import pytest

import main
from regression_engine.agent import AIBrowserAgent
from regression_engine.config import Settings, get_settings
from regression_engine.execution import ScriptRunner
from regression_engine.history import ExecutionHistory
from regression_engine.models import (
    CaseStatus,
    PipelineStage,
    RecoveryStatus,
    RegressionReport,
    ScriptRunStatus,
    StageStatus,
)
from regression_engine.pipeline import RegressionPipeline
from tests.demo_app.server import start_server
from tests.scripted_model import ScriptedTester

DEMO_PLAN = Path(__file__).parent / "demo_app" / "demo_plan.json"
PASSWORD = "Secr3t!pass"
S = PipelineStage


@pytest.fixture(scope="module")
def app_url():
    server = start_server()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def environ(**extra) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "DEMO_PASSWORD" and not k.startswith("ZTR_")}
    env.update({"DEMO_PASSWORD": PASSWORD, **extra})
    return env


def settings_for(out: Path) -> Settings:
    return Settings(ZTR_OUTPUT_DIR=str(out), ZTR_HEADLESS=True, ZTR_DEFAULT_TIMEOUT_MS=3000, ZTR_STEP_TIMEOUT_S=60)


def pipeline(settings, run_id, app_url, env=None, **kwargs) -> RegressionPipeline:
    return RegressionPipeline(settings, ScriptedTester().model(), run_id, environ=env or environ(),
                              app_url=app_url, llm_name="test:scripted", **kwargs)


def statuses(case_run) -> dict[PipelineStage, StageStatus]:
    return {s.stage: s.status for s in case_run.stages}


def two_case_plan(tmp_path) -> Path:
    plan = json.loads(DEMO_PLAN.read_text(encoding="utf-8"))
    second = json.loads(json.dumps(plan["test_cases"][0]))
    second["id"], second["title"] = "TC-DEMO-002", "Same flow, second test case"
    plan["test_cases"].append(second)
    path = tmp_path / "plans" / "two_cases.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(plan, indent=2), encoding="utf-8")
    return path


def test_complete_workflow_and_history(tmp_path, app_url):
    settings = settings_for(tmp_path / "out")
    plan_bytes = DEMO_PLAN.read_bytes()

    first = pipeline(settings, "run-1", app_url)
    report = asyncio.run(first.run(DEMO_PLAN))
    path = first.write_report()

    assert report.finished and report.summary.total == 1 and report.summary.passed == 1
    plan_run = report.plans[0]
    assert [s.stage for s in plan_run.stages] == [S.PLAN_READING, S.PLAN_VALIDATION]
    assert all(s.status == StageStatus.COMPLETED for s in plan_run.stages)
    case = plan_run.cases[0]
    assert case.status == CaseStatus.PASSED and case.previous_status is None, case.reason
    assert statuses(case) == {
        S.AI_EXECUTION: StageStatus.COMPLETED, S.DOM_CAPTURE: StageStatus.COMPLETED,
        S.LOCATOR_IDENTIFICATION: StageStatus.COMPLETED, S.SCRIPT_GENERATION: StageStatus.COMPLETED,
        S.SCRIPT_VALIDATION: StageStatus.COMPLETED, S.PLAYWRIGHT_EXECUTION: StageStatus.COMPLETED,
        S.FAILURE_CLASSIFICATION: StageStatus.SKIPPED, S.AI_RECOVERY: StageStatus.SKIPPED,
        S.FINAL_RESULT: StageStatus.COMPLETED,
    }
    assert case.stage(S.LOCATOR_IDENTIFICATION).details["elements"] > 0
    assert case.stage(S.SCRIPT_GENERATION).details["status"] == "generated" and case.script_version == 1
    assert case.playwright_status == ScriptRunStatus.PASSED and case.ai_status == "passed"
    assert all(s.started_at and s.finished_at for s in case.stages if s.status != StageStatus.SKIPPED)

    # reports, live status, preserved plan
    assert path.name == "regression_run-1.json"
    assert RegressionReport.model_validate_json(path.read_text(encoding="utf-8")).summary.passed == 1
    assert Path(plan_run.playwright_report).is_file() and plan_run.recovery_report is None
    assert json.loads(Path(report.status_file).read_text(encoding="utf-8"))["finished"] is True
    assert plan_run.plan_unchanged and DEMO_PLAN.read_bytes() == plan_bytes
    assert Path(plan_run.preserved_copy).read_bytes() == plan_bytes
    assert PASSWORD not in path.read_text(encoding="utf-8")

    # second run: history, previous status, earlier script version untouched
    second = pipeline(settings, "run-2", app_url)
    report2 = asyncio.run(second.run(DEMO_PLAN, case_ids=["TC-DEMO-001"]))
    case2 = report2.plans[0].cases[0]
    assert case2.status == CaseStatus.PASSED and case2.previous_status == CaseStatus.PASSED
    assert report2.script_versions.checked >= 1 and report2.script_versions.preserved
    history = ExecutionHistory(settings.history_dir).entries("DEMO-SELFTEST", "TC-DEMO-001")
    assert [(e.run_id, e.status) for e in history] == [("run-1", CaseStatus.PASSED), ("run-2", CaseStatus.PASSED)]
    assert history[1].previous_status == CaseStatus.PASSED and history[1].script_version >= 1


def test_failed_script_goes_through_classification_and_recovery(tmp_path, app_url):
    settings = settings_for(tmp_path / "out")
    run = pipeline(settings, "run-r", app_url)
    # the script process gets a wrong password: the script fails although the AI execution passed
    run.runner = ScriptRunner(settings, "run-r", app_url=app_url, environ=environ(DEMO_PASSWORD="bad-pass-123"))

    report = asyncio.run(run.run(DEMO_PLAN))
    run.write_report()

    case = report.plans[0].cases[0]
    assert case.playwright_status == ScriptRunStatus.FAILED
    classification = case.stage(S.FAILURE_CLASSIFICATION)
    assert classification.status == StageStatus.COMPLETED
    assert classification.details["suspected"] == "application_defect" and classification.details["failed_step"] == "S4"
    recovery = case.stage(S.AI_RECOVERY)
    assert recovery.status == StageStatus.COMPLETED and recovery.details["attempts"] >= 1
    # the agent passes with the plan's data and the script is the same: no automatic verdict
    assert case.status == CaseStatus.NEEDS_REVIEW and case.recovery_status == RecoveryStatus.NEEDS_REVIEW
    assert case.failure_classified_by == "ai_recovery"
    assert Path(report.plans[0].recovery_report).is_file()
    text = Path(report.plans[0].recovery_report).read_text(encoding="utf-8")
    assert "bad-pass-123" not in text and PASSWORD not in text


class _CrashingAgent:
    """Crashes on TC-DEMO-001, executes every other test case for real."""

    def __init__(self, real: AIBrowserAgent) -> None:
        self.real = real

    async def execute(self, plan, case, investigation=None):
        if case.id == "TC-DEMO-001":
            raise RuntimeError(f"browser crashed while using {PASSWORD}")
        return await self.real.execute(plan, case, investigation)


def test_unexpected_error_does_not_stop_the_suite(tmp_path, app_url):
    settings = settings_for(tmp_path / "out")
    plan_path = two_case_plan(tmp_path)
    agent = _CrashingAgent(AIBrowserAgent(settings, ScriptedTester().model(), "run-c"))
    run = pipeline(settings, "run-c", app_url, agent=agent, recover=False)

    report = asyncio.run(run.run(plan_path))

    crashed, ok = report.plans[0].cases
    assert crashed.status == CaseStatus.ERROR and "unexpected error in ai_execution" in crashed.reason
    assert PASSWORD not in crashed.reason and PASSWORD not in Path(crashed.error_log).read_text(encoding="utf-8")
    assert crashed.stage(S.AI_EXECUTION).status == StageStatus.ERROR
    assert crashed.stage(S.PLAYWRIGHT_EXECUTION).status == StageStatus.SKIPPED
    assert crashed.stage(S.FINAL_RESULT).status == StageStatus.COMPLETED
    assert ok.status == CaseStatus.PASSED, ok.reason
    assert report.summary.error == 1 and report.summary.passed == 1
    assert [e.status for e in ExecutionHistory(settings.history_dir).entries()] == [CaseStatus.ERROR, CaseStatus.PASSED]


class _FailingAgent:
    """Fails TC-DEMO-001, passes every other test case, and counts the executions."""

    def __init__(self, *args, **kwargs) -> None:
        self.calls = []
        _FailingAgent.last = self

    async def execute(self, plan, case, investigation=None):
        from regression_engine.models import Status, TestCaseResult
        from regression_engine.utils import utc_now

        self.calls.append(case.id)
        status = Status.FAILED if case.id == "TC-DEMO-001" else Status.PASSED
        return TestCaseResult(run_id="run-once", plan_id=plan.plan_id, test_case_id=case.id,
                              name=case.name or case.id, started_at=utc_now(), status=status)


def test_a_failed_case_runs_once_and_the_next_case_follows(tmp_path, app_url, monkeypatch):
    monkeypatch.delenv("ZTR_AI_MAX_ATTEMPTS", raising=False)
    settings = Settings(_env_file=None, ZTR_OUTPUT_DIR=str(tmp_path / "out"))
    plan_path = two_case_plan(tmp_path)

    # the complete workflow (`run`)
    agent = _FailingAgent()
    report = asyncio.run(pipeline(settings, "run-once", app_url, agent=agent, recover=False, ai_only=True).run(plan_path))
    assert agent.calls == ["TC-DEMO-001", "TC-DEMO-002"]
    assert [c.status for c in report.plans[0].cases] == [CaseStatus.FAILED, CaseStatus.PASSED]

    # the AI-only command (`execute`)
    from regression_engine.test_plan import TestPlanReader

    monkeypatch.setattr("regression_engine.agent.AIBrowserAgent", _FailingAgent)
    plan = TestPlanReader(settings, env=environ()).read(plan_path)
    results = asyncio.run(main.execute_cases([plan], settings, None, "run-once", generate_scripts=False))
    assert _FailingAgent.last.calls == ["TC-DEMO-001", "TC-DEMO-002"]
    assert [r.status.value for r in results] == ["failed", "passed"]


def test_ai_failure_generates_no_script(tmp_path, app_url):
    settings = settings_for(tmp_path / "out")
    run = pipeline(settings, "run-f", app_url, env=environ(DEMO_PASSWORD="wrong-pass-1"))

    report = asyncio.run(run.run(DEMO_PLAN))

    case = report.plans[0].cases[0]
    assert case.status == CaseStatus.FAILED and case.reason.startswith("AI execution failed: step S4")
    assert any(o.step_id == "S4" and o.met is False for o in case.expected_results)
    assert case.stage(S.AI_EXECUTION).status == StageStatus.FAILED
    assert case.stage(S.SCRIPT_GENERATION).status == StageStatus.SKIPPED
    assert not (settings.scripts_dir / "DEMO-SELFTEST").exists()


def test_ai_only_run_reports_expected_and_actual(tmp_path, app_url):
    settings = settings_for(tmp_path / "out")
    run = pipeline(settings, "run-a", app_url, ai_only=True, recover=False)

    report = asyncio.run(run.run(DEMO_PLAN))

    case = report.plans[0].cases[0]
    assert case.status == CaseStatus.PASSED and "AI-only run" in case.reason
    assert case.stage(S.LOCATOR_IDENTIFICATION).status == StageStatus.COMPLETED
    assert case.stage(S.SCRIPT_GENERATION).status == StageStatus.SKIPPED
    assert case.stage(S.PLAYWRIGHT_EXECUTION).status == StageStatus.SKIPPED
    assert not (settings.scripts_dir / "DEMO-SELFTEST").exists()
    s4 = next(o for o in case.expected_results if o.step_id == "S4")
    assert s4.expected == "The Profile settings page is displayed" and s4.met is True and s4.actual
    assert any(o.step_id == "EXPECTED" and o.expected == "The Help center page is displayed" for o in case.expected_results)

    from openpyxl import load_workbook
    workbook = load_workbook(report.excel_file)
    summary = list(workbook["Summary"].iter_rows(values_only=True))
    assert summary[1][1:4] == ("TC-DEMO-001", case.test_case_name, "PASS")
    results = list(workbook["Results"].iter_rows(values_only=True))
    assert results[0][3:6] == ("Expected Result", "Actual Result", "Result")
    s4_row = next(r for r in results if r[2] == "S4")
    assert s4_row[3] == "The Profile settings page is displayed" and s4_row[4] and s4_row[5] == "PASS"
    assert len(results) - 1 == len(case.expected_results)


class _UnusedAgent:
    async def execute(self, plan, case, investigation=None):
        raise AssertionError("the agent must not run for an invalid plan")


def test_unreadable_and_invalid_plans(tmp_path, app_url):
    plans = tmp_path / "plans"
    plans.mkdir()
    (plans / "a_broken.json").write_text("{ not json", encoding="utf-8")
    invalid = json.loads(DEMO_PLAN.read_text(encoding="utf-8"))
    invalid["plan_id"] = "INVALID"
    del invalid["test_cases"][0]["steps"][1]["value"]
    (plans / "b_invalid.json").write_text(json.dumps(invalid), encoding="utf-8")
    settings = settings_for(tmp_path / "out")
    run = pipeline(settings, "run-i", None, agent=_UnusedAgent())

    report = asyncio.run(run.run(plans))

    broken, bad = report.plans
    assert broken.stages[0].status == StageStatus.FAILED and "Invalid JSON" in broken.error and not broken.cases
    assert bad.stages[1].stage == S.PLAN_VALIDATION and bad.stages[1].status == StageStatus.FAILED
    assert [c.status for c in bad.cases] == [CaseStatus.BLOCKED]
    assert bad.cases[0].stage(S.AI_EXECUTION).status == StageStatus.SKIPPED


def test_cli_plan_option_and_history(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ZTR_OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("ZTR_LLM_PROVIDER", "openai")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    get_settings.cache_clear()
    try:
        # `--plan` without a command is the complete workflow; without an LLM key it refuses to start
        assert main.main(["--plan", str(DEMO_PLAN)]) == main.EXIT_FAILED
        assert "OPENAI_API_KEY" in capsys.readouterr().err
        assert main.main(["history"]) == main.EXIT_OK
        assert "No execution history" in capsys.readouterr().out
    finally:
        get_settings.cache_clear()
