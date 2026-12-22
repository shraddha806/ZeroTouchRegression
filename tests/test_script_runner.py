"""Playwright execution engine: generated scripts executed with pytest, without the AI agent.

The demo case is executed once by the AI agent (scripted model) and its
script generated; every test then works on its own copy of the generated
scripts so recorded executions do not leak between tests.
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from regression_engine.agent import AIBrowserAgent
from regression_engine.codegen import PlaywrightScriptGenerator
from regression_engine.codegen.registry import ScriptRegistry
from regression_engine.config import Settings
from regression_engine.execution import ScriptRunner
from regression_engine.execution.process import ProcessOutcome
from regression_engine.execution.results import JunitOutcome, classify
from regression_engine.models import (
    GenerationStatus,
    ScriptApproval,
    ScriptManifest,
    ScriptRunReport,
    ScriptRunStatus,
    ScriptStepStatus,
    Status,
)
from openpyxl import load_workbook

from regression_engine.reporting import Reporter
from regression_engine.reporting.excel import script_outcomes, write_script_excel
from regression_engine.test_plan import TestPlanReader
from regression_engine.utils import utc_now
from tests.demo_app.server import start_server
from tests.scripted_model import ScriptedTester

DEMO_PLAN = Path(__file__).parent / "demo_app" / "demo_plan.json"
PASSWORD = "Secr3t!pass"
STEP_IDS = ["START"] + [f"S{i}" for i in range(1, 13)] + ["EXPECTED"]


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    server = start_server()
    app_url = f"http://127.0.0.1:{server.server_address[1]}"
    out = tmp_path_factory.mktemp("generated")
    settings = Settings(ZTR_OUTPUT_DIR=str(out), ZTR_HEADLESS=True, ZTR_STEP_TIMEOUT_S=60)
    plan = TestPlanReader(settings, env={"DEMO_PASSWORD": PASSWORD}).read(DEMO_PLAN)
    plan = plan.model_copy(update={"application_url": app_url})
    case = plan.test_cases[0]
    execution = asyncio.run(AIBrowserAgent(settings, ScriptedTester().model(), "run-ai").execute(plan, case))
    assert execution.status == Status.PASSED
    generation = PlaywrightScriptGenerator(settings).generate(plan, case, Path(execution.artifacts_dir), execution)
    assert generation.status == GenerationStatus.GENERATED, generation.reason
    yield {"app_url": app_url, "plan": plan, "case": case, "scripts": out / "generated_scripts"}
    server.shutdown()


def environ(**extra) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "DEMO_PASSWORD" and not k.startswith("ZTR_")}
    env.update(extra)
    return env


def engine(tmp_path, demo, env=None, app_url=None, **settings) -> ScriptRunner:
    out = tmp_path / "out"
    shutil.copytree(demo["scripts"], out / "generated_scripts")
    config = Settings(ZTR_OUTPUT_DIR=str(out), ZTR_HEADLESS=True, ZTR_DEFAULT_TIMEOUT_MS=5000, **settings)
    config.ensure_output_dirs()
    return ScriptRunner(config, "run-pw", app_url=app_url, environ=env if env is not None else environ())


def manifest(runner: ScriptRunner) -> ScriptManifest:
    return ScriptRegistry(runner.settings.scripts_dir).existing("DEMO-SELFTEST", "TC-DEMO-001")


def test_script_reproduces_the_ai_execution(tmp_path, demo):
    runner = engine(tmp_path, demo)
    script_path = runner.registry.script_path(manifest(runner), manifest(runner).latest)
    original = script_path.read_bytes()

    report = runner.run_plan(demo["plan"])
    result = report.results[0]

    assert result.status == ScriptRunStatus.PASSED, result.reason
    assert result.initial_execution and result.reproduction.reproduced is True
    assert result.reproduction.source_run_id == "run-ai" and result.reproduction.ai_status == "passed"
    assert "reproduced the passed AI execution of run run-ai" in result.reproduction.summary
    assert [s.step_id for s in result.steps] == STEP_IDS
    assert all(s.status == ScriptStepStatus.PASSED and s.reproduced for s in result.steps)
    s4 = next(s for s in result.steps if s.step_id == "S4")
    assert s4.ai_status == "passed" and s4.url_after.endswith("/profile.html")
    assert s4.actual_result == "Confirmed by the step's assertions: The Profile settings page is displayed"
    assert result.duration_ms > 0 and result.script_duration_ms > 0 and s4.started_at is not None
    assert result.command[1:3] == ["-m", "pytest"] and result.exit_code == 0
    assert not result.assertion_failures and not result.screenshots and result.trace is None
    assert result.preconditions == ["Demo app is running (python -m tests.demo_app.server)"]

    log = Path(result.log_file).read_text(encoding="utf-8")
    assert "TC-DEMO-001: PASSED" in log and "1 passed" in log
    assert PASSWORD not in log and PASSWORD not in Path(result.result_file).read_text(encoding="utf-8")
    assert Path(result.junit_file).is_file()
    assert report.summary.total == report.summary.passed == report.summary.reproduced == 1
    assert report.environment["runner"] == "pytest" and report.environment["playwright_version"]

    path = Reporter(runner.settings).write_json(report)
    assert path.name == "playwright_run-pw_DEMO-SELFTEST.json"
    saved = ScriptRunReport.model_validate_json(path.read_text(encoding="utf-8"))
    assert saved.results[0].status == ScriptRunStatus.PASSED and PASSWORD not in path.read_text(encoding="utf-8")

    sheet = write_script_excel("run-pw", [report], runner.settings.reports_dir / "playwright_run-pw.xlsx")
    workbook = load_workbook(sheet)
    summary = list(workbook["Summary"].iter_rows(values_only=True))
    assert summary[1][1] == "TC-DEMO-001" and summary[1][3] == "PASS"
    rows = list(workbook["Results"].iter_rows(values_only=True))[1:]
    s4_row = next(r for r in rows if r[2] == "S4")
    assert s4_row[3] == "The Profile settings page is displayed" and s4_row[5] == "PASS"
    assert s4_row[4].startswith("Passed: ")
    assert {r[5] for r in rows} <= {"PASS", "NOT AUTOMATED"}

    # scripts are executed as generated, never modified
    assert script_path.read_bytes() == original
    assert not list(script_path.parent.glob("__pycache__"))
    version = manifest(runner).latest
    assert version.first_execution.status == ScriptRunStatus.PASSED and version.first_execution.run_id == "run-pw"

    runner.run_id = "run-pw-2"
    again = runner.run_case(demo["plan"], demo["case"])
    assert again.status == ScriptRunStatus.PASSED and not again.initial_execution
    version = manifest(runner).latest
    assert version.first_execution.run_id == "run-pw" and version.last_execution.run_id == "run-pw-2"


def test_failed_assertion_is_recorded_with_screenshot_and_trace(tmp_path, demo):
    runner = engine(tmp_path, demo, env=environ(DEMO_PASSWORD="bad-pass-123"))

    result = runner.run_case(demo["plan"], demo["case"])

    assert result.status == ScriptRunStatus.FAILED
    assert result.reason == "assertion failed at S4: The Profile settings page is displayed"
    failure = result.assertion_failures[0]
    assert failure.step_id == "S4" and failure.message == "The Profile settings page is displayed"
    assert failure.expected_results == ["The Profile settings page is displayed"] and failure.details
    steps = {s.step_id: s for s in result.steps}
    assert steps["S4"].status == ScriptStepStatus.FAILED and steps["S4"].reproduced is False
    assert steps["S4"].actual_result.startswith("Not met: The Profile settings page is displayed")
    assert all(steps[f"S{i}"].status == ScriptStepStatus.NOT_RUN for i in range(5, 13))
    assert steps["S5"].actual_result == "Not run: an earlier step did not pass"
    assert result.screenshots == [steps["S4"].screenshot] and Path(steps["S4"].screenshot).is_file()
    assert result.trace and Path(result.trace).is_file()
    assert result.reproduction.reproduced is False and "did not reproduce" in result.reproduction.summary
    assert "bad-pass-123" not in Path(result.log_file).read_text(encoding="utf-8")
    assert manifest(runner).latest.first_execution.status == ScriptRunStatus.FAILED

    outcomes = {o[0]: o for o in script_outcomes(result)}
    assert outcomes["S4"][3] == "FAIL" and outcomes["S4"][2].startswith("AssertionError: The Profile settings page")
    assert outcomes["S5"][3] == "NOT RUN"


def test_action_that_cannot_be_performed_is_an_error(tmp_path, demo):
    site = tmp_path / "site"
    site.mkdir()
    (site / "login.html").write_text("<html><body><h1>Maintenance</h1></body></html>", encoding="utf-8")
    import functools
    import threading
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        runner = engine(tmp_path, demo, app_url=f"http://127.0.0.1:{server.server_address[1]}")
        result = runner.run_case(demo["plan"], demo["case"])
    finally:
        server.shutdown()

    assert result.status == ScriptRunStatus.ERROR
    assert result.reason.startswith("S2 could not be completed:")
    steps = {s.step_id: s for s in result.steps}
    assert steps["S2"].status == ScriptStepStatus.ERROR and Path(steps["S2"].screenshot).is_file()
    assert not result.assertion_failures and result.reproduction.reproduced is False


def test_time_limit_stops_the_script(tmp_path, demo):
    runner = engine(tmp_path, demo, ZTR_SCRIPT_TIMEOUT_S=2)

    result = runner.run_case(demo["plan"], demo["case"])

    assert result.status == ScriptRunStatus.ERROR
    assert result.reason == "the script did not finish within 2s and was stopped"
    assert result.exit_code is None and result.duration_ms < 60_000


def test_blocked_test_cases_are_not_executed(tmp_path, demo):
    plan, case = demo["plan"], demo["case"]

    other = plan.model_copy(update={"test_cases": [case.model_copy(update={"id": "TC-OTHER"})]})
    result = engine(tmp_path / "a", demo).run_case(other, other.test_cases[0])
    assert result.status == ScriptRunStatus.BLOCKED and "no generated script" in result.reason
    assert result.reproduction.reproduced is None and result.reproduction.summary.startswith("not verified")

    runner = engine(tmp_path / "b", demo, ZTR_SCRIPT_AUTO_APPROVE=False)
    result = runner.run_case(plan, case)
    assert result.status == ScriptRunStatus.BLOCKED and "awaiting approval" in result.reason
    assert result.script_version == 1 and result.exit_code is None and not result.steps
    m = manifest(runner)
    runner.registry.approve(m, m.latest, ScriptApproval(approved_by="qa", approved_at=utc_now()))
    assert runner.catalog.approved_script(plan, case).version.approval.approved_by == "qa"
    assert manifest(runner).latest.first_execution is None  # blocked runs are not executions

    runner = engine(tmp_path / "c", demo)
    path = runner.registry.script_path(manifest(runner), manifest(runner).latest)
    path.write_text(path.read_text(encoding="utf-8") + "\n# tweak\n", encoding="utf-8")
    result = runner.run_case(plan, case)
    assert result.status == ScriptRunStatus.BLOCKED and "was modified after it was generated" in result.reason

    steps = [s.model_copy(update={"expected_result": "Something else"}) if s.id == "S6" else s for s in case.steps]
    changed = plan.model_copy(update={"test_cases": [case.model_copy(update={"steps": steps})]})
    result = engine(tmp_path / "d", demo).run_case(changed, changed.test_cases[0])
    assert result.status == ScriptRunStatus.BLOCKED and "changed in the plan" in result.reason

    no_secret = TestPlanReader(Settings(), env={}).read(DEMO_PLAN).model_copy(update={"application_url": demo["app_url"]})
    result = engine(tmp_path / "e", demo).run_case(no_secret, no_secret.test_cases[0])
    assert result.status == ScriptRunStatus.BLOCKED and result.reason.endswith("DEMO_PASSWORD")

    result = engine(tmp_path / "f", demo, app_url="http://127.0.0.1:9").run_case(plan, case)
    assert result.status == ScriptRunStatus.BLOCKED and "not reachable" in result.reason


def test_engine_does_not_load_the_ai_agent():
    code = ("import sys, regression_engine.execution, regression_engine.reporting; "
            "loaded = [m for m in sys.modules if m.startswith(('browser_use', 'regression_engine.agent'))]; "
            "print(loaded); sys.exit(1 if loaded else 0)")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          cwd=Path(__file__).parent.parent, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr


def test_classification_without_usable_results():
    log = Path(tempfile.mkdtemp()) / "execution.log"
    log.write_text("ImportError: something broke\n", encoding="utf-8")
    crashed = ProcessOutcome([], 1, False, 10)

    no_results = classify(None, crashed, JunitOutcome("error", "collection failure"), log, 60)
    assert no_results.status == ScriptRunStatus.ERROR and "no results" in no_results.reason
    assert "collection failure" in no_results.reason

    disagree = classify({"status": "passed", "steps": []}, crashed, JunitOutcome("failed", "boom"), log, 60)
    assert disagree.status == ScriptRunStatus.ERROR and "pytest did not" in disagree.reason

    missing = classify({"status": "error", "missing_test_data": ["DEMO_PASSWORD"], "error": "Missing DEMO_PASSWORD",
                        "steps": []}, crashed, JunitOutcome("failed"), log, 60)
    assert missing.status == ScriptRunStatus.BLOCKED

    launch = classify({"status": "error", "error": "BrowserType.launch: Executable doesn't exist", "steps": []},
                      crashed, JunitOutcome("failed"), log, 60)
    assert launch.status == ScriptRunStatus.ERROR and "Executable" in launch.reason
    assert json.dumps(launch.reason)
