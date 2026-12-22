"""Playwright script generation from a real AI execution of the demo test case.

The demo case is executed once (real Chromium, Browser Use agent loop with a
scripted model); the generated script is then inspected and run on its own.
"""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from regression_engine.agent import AIBrowserAgent
from regression_engine.codegen import PlaywrightScriptGenerator, find_case_dir
from regression_engine.config import Settings
from regression_engine.models import GenerationStatus, ScriptManifest, Status
from regression_engine.test_plan import TestPlanReader
from tests.demo_app.server import start_server
from tests.scripted_model import ScriptedTester

pytestmark = pytest.mark.browser

DEMO_PLAN = Path(__file__).parent / "demo_app" / "demo_plan.json"
PASSWORD = "Secr3t!pass"


@pytest.fixture(scope="module")
def executed(tmp_path_factory):
    server = start_server()
    app_url = f"http://127.0.0.1:{server.server_address[1]}"
    out = tmp_path_factory.mktemp("execution")
    settings = Settings(ZTR_OUTPUT_DIR=str(out), ZTR_HEADLESS=True, ZTR_STEP_TIMEOUT_S=60)
    plan = TestPlanReader(settings, env={"DEMO_PASSWORD": PASSWORD}).read(DEMO_PLAN)
    plan = plan.model_copy(update={"application_url": app_url})
    case = plan.test_cases[0]
    result = asyncio.run(AIBrowserAgent(settings, ScriptedTester().model(), "run-1").execute(plan, case))
    assert result.status == Status.PASSED
    yield {"app_url": app_url, "plan": plan, "case": case, "result": result, "case_dir": Path(result.artifacts_dir)}
    server.shutdown()


def generator(tmp_path: Path) -> PlaywrightScriptGenerator:
    return PlaywrightScriptGenerator(Settings(ZTR_OUTPUT_DIR=str(tmp_path)))


def generate(tmp_path, executed, plan=None, case=None, execution=None):
    plan = plan or executed["plan"]
    return generator(tmp_path).generate(plan, case or plan.test_cases[0], executed["case_dir"], execution)


def run_script(path: Path, app_url: str, result_file: Path, **env) -> subprocess.CompletedProcess:
    environment = {k: v for k, v in os.environ.items() if k != "DEMO_PASSWORD"}
    environment.update(ZTR_APP_URL=app_url, **env)
    return subprocess.run([sys.executable, str(path), "--result", str(result_file), "--artifacts", str(result_file.parent)],
                          env=environment, capture_output=True, text=True, timeout=180)


def test_generates_versioned_script_with_meaningful_assertions(tmp_path, executed):
    result = generate(tmp_path, executed)

    assert result.status == GenerationStatus.GENERATED, result.reason
    assert result.version == 1 and not result.review_required and not result.warnings
    path = Path(result.script_path)
    assert path.name == "test_tc_demo_001_v001.py"
    assert path.parent == tmp_path / "generated_scripts" / "DEMO-SELFTEST" / "TC-DEMO-001"
    source = path.read_text(encoding="utf-8")
    compile(source, path.name, "exec")

    assert PASSWORD not in source and "'password': ('DEMO_PASSWORD', None)" in source
    assert "password_field.fill(value('{{password}}'))" in source
    assert "username_field.fill(value('{{username}}'))" in source
    assert "'script_version': 1" in source and "'test_case_id': 'TC-DEMO-001'" in source
    assert "'source_run_id': 'run-1'" in source

    # stable locators with a structural fallback
    assert 'page.get_by_role("button", name="Sign in", exact=True).or_(page.get_by_test_id("sign-in"))' in source
    # assertions derived from the original expected results, with the expected result as message
    expected_assertions = [
        "expect(page, 'The Profile settings page is displayed').to_have_url(path_pattern('/profile.html'))",
        "expect(page.get_by_role('heading', name='Profile settings', exact=True), 'The Profile settings page is displayed').to_be_visible()",
        "expect(country_dropdown.locator(\"option:checked\"), 'Germany is selected').to_have_text('Germany')",
        "expect(subscribe_to_newsletter_checkbox, 'The checkbox is checked').to_be_checked()",
        "expect(pro_radio, 'Pro is selected and Basic is not').to_be_checked()",
        "expect(page.get_by_role('radio', name='Basic', exact=True), 'Pro is selected and Basic is not').not_to_be_checked()",
        "expect(page.get_by_role('dialog', name='Confirm changes', exact=True), 'A Confirm changes dialog shows the chosen country, newsletter and plan').to_be_visible()",
        "expect(page.get_by_role('status'), \"The dialog closes and 'Profile saved' is shown\").to_contain_text('Profile saved')",
        "expect(page.get_by_role('dialog', name='Confirm changes', exact=True), \"The dialog closes and 'Profile saved' is shown\").to_be_hidden()",
        "expect(page.get_by_role('status'), \"'Account deleted' is shown\").to_contain_text('Account deleted')",
        "expect(page.get_by_role('heading', name='Help center', exact=True), 'The Help center page is displayed').to_be_visible()",
    ]
    for line in expected_assertions:
        assert line in source, line
    assert "with t.dialog(accept=True, message='Are you sure you want to delete your account?'):" in source
    assert "t.popup()" not in source
    # every expected result is preserved verbatim in the step table
    for step in executed["case"].steps:
        if step.expected_result:
            assert repr([step.expected_result]) in source

    manifest = ScriptManifest.model_validate_json((path.parent / "manifest.json").read_text(encoding="utf-8"))
    version = manifest.versions[0]
    assert manifest.latest_version == 1 and version.source_run_id == "run-1" and version.plan_fingerprint
    assert version.assertion_counts["expected_result"] >= 10 and version.assertion_counts["plan_assertion"] == 1
    assert all(c.assertions for c in version.expected_results)
    index = json.loads((tmp_path / "generated_scripts" / "index.json").read_text(encoding="utf-8"))
    assert index["scripts"]["DEMO-SELFTEST/TC-DEMO-001"]["script"] == "DEMO-SELFTEST/TC-DEMO-001/test_tc_demo_001_v001.py"


def test_generated_script_runs_without_the_ai_agent(tmp_path, executed):
    path = Path(generate(tmp_path, executed).script_path)

    passed = run_script(path, executed["app_url"], tmp_path / "ok" / "result.json", DEMO_PASSWORD=PASSWORD)
    assert passed.returncode == 0, passed.stdout + passed.stderr
    report = json.loads((tmp_path / "ok" / "result.json").read_text(encoding="utf-8"))
    assert report["status"] == "passed" and report["script"]["test_case_id"] == "TC-DEMO-001"
    assert [s["step_id"] for s in report["steps"]] == ["START"] + [f"S{i}" for i in range(1, 13)] + ["EXPECTED"]
    assert all(s["status"] == "passed" for s in report["steps"])
    assert report["steps"][4]["expected_results"] == ["The Profile settings page is displayed"]

    failed = run_script(path, executed["app_url"], tmp_path / "bad" / "result.json", DEMO_PASSWORD="wrong", ZTR_TIMEOUT_MS="3000")
    assert failed.returncode == 1
    report = json.loads((tmp_path / "bad" / "result.json").read_text(encoding="utf-8"))
    steps = {s["step_id"]: s for s in report["steps"]}
    assert report["status"] == "failed" and steps["S4"]["status"] == "failed"
    assert "The Profile settings page is displayed" in steps["S4"]["error"]
    assert Path(steps["S4"]["screenshot"]).is_file()
    assert all(steps[f"S{i}"]["status"] == "skipped" for i in range(5, 13))

    missing = run_script(path, executed["app_url"], tmp_path / "missing" / "result.json")
    assert missing.returncode == 1 and "DEMO_PASSWORD" in missing.stdout


def test_versions_only_change_with_content(tmp_path, executed):
    first = generate(tmp_path, executed)
    again = generate(tmp_path, executed)
    newer_run = executed["result"].model_copy(update={"run_id": "run-2"})
    confirmed = generate(tmp_path, executed, execution=newer_run)

    assert again.status == confirmed.status == GenerationStatus.UNCHANGED
    assert again.script_path == confirmed.script_path == first.script_path and confirmed.version == 1
    manifest = ScriptManifest.model_validate_json((Path(first.script_path).parent / "manifest.json").read_text("utf-8"))
    assert manifest.versions[0].confirmed_by_runs == ["run-2"]

    case = executed["case"]
    steps = [s.model_copy(update={"expected_result": "Nothing in particular"}) if s.id == "S6" else s for s in case.steps]
    changed = executed["plan"].model_copy(update={"test_cases": [case.model_copy(update={"steps": steps})]})
    stale = generate(tmp_path, executed, plan=changed)
    assert stale.status == GenerationStatus.REJECTED and "changed in the plan" in stale.reason

    unfingerprinted = executed["result"].model_copy(update={"plan_fingerprint": None})
    review = generate(tmp_path, executed, plan=changed, execution=unfingerprinted)
    assert review.status == GenerationStatus.GENERATED and review.version == 2 and review.review_required
    assert any("Nothing in particular" in w for w in review.warnings)
    source = Path(review.script_path).read_text(encoding="utf-8")
    assert "# REVIEW: no assertion could be derived from the expected result: 'Nothing in particular'" in source
    assert Path(first.script_path).is_file()  # earlier versions are kept


def test_no_script_for_failed_executions(tmp_path, executed):
    result = executed["result"]
    failed = result.model_copy(update={"status": Status.FAILED})
    step_failed = result.model_copy(update={"step_results": [
        s.model_copy(update={"status": Status.SKIPPED}) if s.step_id == "S12" else s for s in result.step_results
    ]})

    for execution in (failed, step_failed):
        outcome = generate(tmp_path, executed, execution=execution)
        assert outcome.status == GenerationStatus.SKIPPED and outcome.script_path is None
    assert not (tmp_path / "generated_scripts").exists()


def test_no_script_without_meaningful_assertions(tmp_path, executed):
    case = executed["case"]
    steps = [s.model_copy(update={"expected_result": None}) for s in case.steps if s.id != "S12"]
    bare = executed["plan"].model_copy(update={"test_cases": [
        case.model_copy(update={"steps": steps, "expected_results": []})
    ]})
    execution = executed["result"].model_copy(update={"plan_fingerprint": None})

    outcome = generate(tmp_path, executed, plan=bare, execution=execution)

    assert outcome.status == GenerationStatus.REJECTED
    assert "would only replay actions" in outcome.reason and "no expected results" in outcome.reason


def test_finds_the_latest_execution_of_a_case(executed):
    runs_dir = executed["case_dir"].parent.parent
    assert find_case_dir(runs_dir, "DEMO-SELFTEST", "TC-DEMO-001") == executed["case_dir"]
    assert find_case_dir(runs_dir, "DEMO-SELFTEST", "TC-DEMO-001", run_id="run-1") == executed["case_dir"]
    assert find_case_dir(runs_dir, "OTHER-PLAN", "TC-DEMO-001") is None
