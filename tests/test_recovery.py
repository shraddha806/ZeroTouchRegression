"""Failure analysis and self-healing of failed generated scripts.

The demo case is executed once by the AI agent and its script generated
against the original demo app. Each test then runs the script against a
changed copy of the app, and the recovery engine (same scripted model for
the analysis and the browser agent) has to tell automation issues from
application defects.
"""

import asyncio
import functools
import os
import shutil
import threading
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pydantic
import pytest

from regression_engine.agent import AIBrowserAgent
from regression_engine.analysis import AnalysisError
from regression_engine.codegen import PlaywrightScriptGenerator
from regression_engine.codegen.registry import ScriptRegistry
from regression_engine.config import Settings
from regression_engine.execution import ScriptRunner
from regression_engine.models import (
    ExpectedResultCoverage,
    FailureClassification,
    GenerationStatus,
    RecoveryReport,
    RecoveryStatus,
    ReproductionCheck,
    ScriptCaseResult,
    ScriptManifest,
    ScriptRunStatus,
    ScriptStepResult,
    ScriptStepStatus,
    ScriptVersion,
    Status,
)
from regression_engine.recovery import RecoveryEngine
from regression_engine.reporting import Reporter
from regression_engine.test_plan import TestPlanReader
from tests.demo_app.server import SITE_DIR, start_server
from tests.scripted_model import ScriptedTester

DEMO_PLAN = Path(__file__).parent / "demo_app" / "demo_plan.json"
PASSWORD = "Secr3t!pass"
SIGN_IN_BUTTON = '<button id="sign-in" type="submit" data-testid="sign-in">Sign in</button>'


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    server = start_server()
    app_url = f"http://127.0.0.1:{server.server_address[1]}"
    out = tmp_path_factory.mktemp("generated")
    settings = Settings(ZTR_OUTPUT_DIR=str(out), ZTR_HEADLESS=True, ZTR_STEP_TIMEOUT_S=60)
    plan = TestPlanReader(settings, env={"DEMO_PASSWORD": PASSWORD}).read(DEMO_PLAN)
    case = plan.test_cases[0]
    execution = asyncio.run(AIBrowserAgent(settings, ScriptedTester().model(), "run-ai").execute(
        plan.model_copy(update={"application_url": app_url}), case))
    assert execution.status == Status.PASSED
    generation = PlaywrightScriptGenerator(settings).generate(plan, case, Path(execution.artifacts_dir), execution)
    assert generation.status == GenerationStatus.GENERATED, generation.reason
    yield {"plan": plan, "case": case, "scripts": out / "generated_scripts"}
    server.shutdown()


@pytest.fixture
def changed_app(tmp_path):
    """Serve a copy of the demo app with one replacement in login.html."""
    servers = []

    def serve(old: str, new: str) -> str:
        site = tmp_path / f"site{len(servers)}"
        shutil.copytree(SITE_DIR, site)
        login = site / "login.html"
        html = login.read_text(encoding="utf-8")
        assert old in html
        login.write_text(html.replace(old, new), encoding="utf-8")

        class Quiet(SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(site)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}"

    yield serve
    for server in servers:
        server.shutdown()


def environ(**extra) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "DEMO_PASSWORD" and not k.startswith("ZTR_")}
    env.update(extra)
    return env


def setup(tmp_path, demo, app_url, env=None):
    out = tmp_path / "out"
    shutil.copytree(demo["scripts"], out / "generated_scripts")
    settings = Settings(ZTR_OUTPUT_DIR=str(out), ZTR_HEADLESS=True, ZTR_DEFAULT_TIMEOUT_MS=3000, ZTR_STEP_TIMEOUT_S=60)
    settings.ensure_output_dirs()
    env = env if env is not None else environ()
    plan = demo["plan"].model_copy(update={"application_url": app_url})
    failure = ScriptRunner(settings, "run-pw", environ=env).run_case(plan, demo["case"])
    return settings, plan, env, failure


def manifest(settings) -> ScriptManifest:
    return ScriptRegistry(settings.scripts_dir).manifest("DEMO-SELFTEST", "TC-DEMO-001", "")


def test_changed_locator_is_healed_and_validated(tmp_path, demo, changed_app):
    app_url = changed_app(SIGN_IN_BUTTON, '<button id="sign-in" type="submit">Log in</button>')
    settings, plan, env, failure = setup(tmp_path, demo, app_url)
    assert failure.status == ScriptRunStatus.ERROR and failure.reason.startswith("S4 could not be completed")
    v1 = Path(failure.script).read_bytes()

    tester = ScriptedTester()
    engine = RecoveryEngine(settings, tester.model(), "rec-1", environ=env)
    result = asyncio.run(engine.recover_case(plan, demo["case"], failure))

    assert result.final_status == RecoveryStatus.RECOVERED, result.final_reason
    assert result.classification == FailureClassification.LOCATOR_CHANGE
    assert len(result.attempts) == 1
    attempt = result.attempts[0]
    # the same model analysed the evidence, with the screenshot and the plan's original expected result
    assert attempt.analysis.classification == FailureClassification.LOCATOR_CHANGE and tester.analyses[0]["screenshot"]
    prompt = tester.analyses[0]["prompt"]
    assert "- The Profile settings page is displayed" in prompt and "button \"Log in\"" in prompt
    assert any("timed out waiting for an element" in s for s in attempt.signals)
    # the same agent investigated, with the failure brief
    assert attempt.investigation.status == "passed" and attempt.investigation.run_id == "rec-1-a1"
    assert any("failed at step S4" in s for s in tester.instructions_seen)
    # correction: new version with the changed locator; v1 untouched
    correction = result.updated_script
    assert correction.previous_version == 1 and correction.new_version == 2 and "S4" in correction.changed_steps
    s4 = next(c for c in correction.locator_changes if c.step_id == "S4")
    assert any('name="Sign in"' in b for b in s4.before) and any('name="Log in"' in a for a in s4.after)
    assert 'name="Log in"' in correction.diff and Path(correction.diff_file).is_file()
    assert Path(failure.script).read_bytes() == v1
    # validated by re-executing the corrected script; every original expected result asserted and passed
    assert result.final_execution.status == ScriptRunStatus.PASSED and result.final_execution.script_version == 2
    planned = [s.expected_result for s in demo["case"].steps if s.expected_result] + demo["case"].expected_results
    assert sorted(result.expected_results_validated) == sorted(planned)
    m = manifest(settings)
    assert [v.version for v in m.versions] == [1, 2] and m.latest.version == 2
    assert m.latest.recovery.replaces_version == 1 and m.latest.recovery.classification == FailureClassification.LOCATOR_CHANGE
    assert sorted(c.expected for c in m.latest.expected_results) == sorted(planned)
    # the original failed execution is preserved
    preserved = Path(result.original_failure.preserved_dir)
    assert (preserved / "execution.log").is_file() and (preserved / "S4_failure.png").is_file()
    assert (preserved / "S4_failure_dom.json").is_file() and Path(failure.log_file).is_file()

    report = RecoveryReport(recovery_id="rec-1", plan_id=plan.plan_id, plan_name=plan.suite.name, llm="test",
                            max_attempts=2, started_at=result.started_at, results=[result])
    path = Reporter(settings).write_json(report)
    text = path.read_text(encoding="utf-8")
    assert path.name == "recovery_rec-1_DEMO-SELFTEST.json" and PASSWORD not in text
    assert RecoveryReport.model_validate_json(text).results[0].final_status == RecoveryStatus.RECOVERED

    again = ScriptRunner(settings, "run-pw-2", environ=env).run_case(plan, demo["case"])
    assert again.status == ScriptRunStatus.PASSED and again.script_version == 2


def test_application_defect_is_not_healed(tmp_path, demo, changed_app):
    app_url = changed_app('user === "alice" && pass === "Secr3t!pass"', "false")
    settings, plan, env, failure = setup(tmp_path, demo, app_url)
    assert failure.status == ScriptRunStatus.FAILED

    result = asyncio.run(RecoveryEngine(settings, ScriptedTester().model(), "rec-2", environ=env)
                         .recover_case(plan, demo["case"], failure))

    assert result.final_status == RecoveryStatus.FAILED
    assert result.classification == FailureClassification.APPLICATION_DEFECT
    assert result.ai_analysis.classification == FailureClassification.APPLICATION_DEFECT
    assert result.suggested_correction is None and result.updated_script is None
    attempt = result.attempts[0]
    assert attempt.investigation.status == "failed" and attempt.investigation.failed_step_id == "S4"
    assert attempt.investigation.expected_result_met is False and "not changed" in attempt.decision
    assert result.original_failure.assertion.message == "The Profile settings page is displayed"
    assert [v.version for v in manifest(settings).versions] == [1]
    assert result.final_execution is None and not result.expected_results_validated


def test_unexplained_failure_needs_review(tmp_path, demo, changed_app):
    app_url = changed_app("<h1>Sign in</h1>", "<h1>Sign in</h1>")
    settings, plan, env, failure = setup(tmp_path, demo, app_url, env=environ(DEMO_PASSWORD="bad-pass-123"))
    settings.max_recovery_attempts = 1
    assert failure.status == ScriptRunStatus.FAILED

    result = asyncio.run(RecoveryEngine(settings, ScriptedTester().model(), "rec-3", environ=env)
                         .recover_case(plan, demo["case"], failure))

    # the analysis suspects a defect, but the agent (with the plan's test data) passes and the script is unchanged
    assert result.final_status == RecoveryStatus.NEEDS_REVIEW
    attempt = result.attempts[0]
    assert attempt.investigation.status == "passed"
    assert attempt.correction.generation_status == "unchanged" and "identical script" in attempt.decision
    assert len(result.attempts) == 1 and result.final_execution.status == ScriptRunStatus.FAILED
    assert result.final_execution.script_version == 1 and manifest(settings).latest.version == 1
    assert "bad-pass-123" not in RecoveryReport(recovery_id="r", plan_id="p", plan_name="p", llm="t", max_attempts=2,
                                                started_at=result.started_at, results=[result]).model_dump_json()


class _BrokenAgent:
    async def execute(self, plan, case, investigation=None):
        raise RuntimeError("browser crashed")


class _NoAnalysis:
    async def analyze(self, evidence):
        raise AnalysisError("the AI model could not analyse the failure: offline")


def test_at_most_two_attempts(tmp_path, demo):
    settings = Settings(ZTR_OUTPUT_DIR=str(tmp_path), ZTR_MAX_RECOVERY_ATTEMPTS=2)
    shutil.copytree(demo["scripts"], tmp_path / "generated_scripts")
    now = datetime.now(timezone.utc)
    failure = ScriptCaseResult(
        run_id="run-x", plan_id="DEMO-SELFTEST", test_case_id="TC-DEMO-001", test_case_name="demo",
        status=ScriptRunStatus.FAILED, reason="assertion failed at S4: The Profile settings page is displayed",
        script_version=1, started_at=now, reproduction=ReproductionCheck(summary="-"),
        steps=[ScriptStepResult(step_id="S4", description="Click the Sign in button", status=ScriptStepStatus.FAILED,
                                actual_result="Not met", error="AssertionError: The Profile settings page is displayed")],
    )
    engine = RecoveryEngine(settings, None, "rec-4", agent_factory=lambda run_id: _BrokenAgent(), analyzer=_NoAnalysis())

    result = asyncio.run(engine.recover_case(demo["plan"], demo["case"], failure))

    assert len(result.attempts) == 2 and result.final_status == RecoveryStatus.NEEDS_REVIEW
    assert "no validated correction after 2 recovery attempt(s)" in result.final_reason
    assert all("browser crashed" in a.decision and "offline" in a.analysis_error for a in result.attempts)
    assert result.original_failure.expected_results == ["The Profile settings page is displayed"]
    assert any("assertion failed" in s for s in result.attempts[0].signals)
    with pytest.raises(pydantic.ValidationError):
        Settings(ZTR_MAX_RECOVERY_ATTEMPTS=11)


def test_correction_that_weakens_assertions_is_refused():
    now = datetime.now(timezone.utc)
    from regression_engine.models import TestCase, TestStep

    case = TestCase(id="TC", name="c", expected_results=["Done"],
                    steps=[TestStep(id="S1", order=1, description="d", expected_result="Saved")])
    old = ScriptVersion(version=1, file="a", generated_at=now, content_sha256="x", source_run_id="r", source_execution="e",
                        expected_results=[ExpectedResultCoverage(step_id="S1", expected="Saved", assertions=["expect(a)"]),
                                          ExpectedResultCoverage(expected="Done", assertions=["expect(b)"])])
    lost = old.model_copy(update={"version": 2, "expected_results": [
        ExpectedResultCoverage(step_id="S1", expected="Saved", assertions=[]),
        ExpectedResultCoverage(expected="Done", assertions=["expect(b)"])]})
    changed = old.model_copy(update={"version": 2, "expected_results": [
        ExpectedResultCoverage(step_id="S1", expected="Saved or not", assertions=["expect(a)"]),
        ExpectedResultCoverage(expected="Done", assertions=["expect(b)"])]})

    assert RecoveryEngine._weakened(case, old, old) is None
    assert RecoveryEngine._weakened(case, old, lost) == "it no longer asserts: Saved"
    assert RecoveryEngine._weakened(case, old, changed) == "its expected results differ from the test plan's"
