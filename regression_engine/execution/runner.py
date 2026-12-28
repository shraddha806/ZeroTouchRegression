"""Playwright execution engine.

Executes the approved generated scripts of a test plan with the pytest test
runner, one test case at a time, each in its own process and browser, and
records the actual results in a structured report:

    output/script_runs/<run_id>/<plan_id>/<test_case_id>/
        execution.log      everything the test runner and script printed
        result.json        per-step results written by the script
        junit.xml          the test runner's result
        <step>_failure.png full-page screenshot of the failed step
        <step>_failure_dom.json  page state at the failure (URL, title, ARIA snapshot, interactive elements)
        trace.zip          Playwright trace of a failed execution (ZTR_SCRIPT_TRACE)

Each test case ends PASSED, FAILED, BLOCKED or ERROR (see `results.py` and
`catalog.py`) and is compared step by step with the passed AI execution the
script was generated from: the first execution of a script version
establishes whether the script reproduces that execution on its own.

The engine does not use the AI browser agent, and never modifies scripts:
a script that fails stays as it is; failure analysis and recovery are
separate stages.
"""

import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from importlib import metadata
from pathlib import Path

from regression_engine import __version__
from regression_engine.codegen.registry import ScriptRegistry
from regression_engine.config import Settings
from regression_engine.execution.catalog import ApprovedScript, ScriptBlocked, ScriptCatalog, ScriptInvalid
from regression_engine.execution.failure_log import append_run_failure, write_case_failure
from regression_engine.execution.process import PYTEST_INI, pytest_command, run_isolated
from regression_engine.execution.results import (
    build_steps,
    classify,
    load_source_execution,
    read_json,
    read_junit,
)
from regression_engine.models import (
    ReproductionCheck,
    ScriptCaseResult,
    ScriptExecutionRecord,
    ScriptRunReport,
    ScriptRunStatus,
    ScriptRunSummary,
    TestCase,
    TestPlan,
)
from regression_engine.redaction import Redactor
from regression_engine.reporting import Reporter
from regression_engine.utils import safe_name, utc_now

PREFLIGHT_TIMEOUT_S = 10
TEXT_ARTIFACTS = {".log", ".json", ".xml"}


class ScriptRunner:
    def __init__(
        self,
        settings: Settings,
        run_id: str,
        app_url: str | None = None,
        environ: Mapping[str, str] | None = None,
        on_case_done: Callable[[ScriptCaseResult], None] | None = None,
    ) -> None:
        self.settings = settings
        self.run_id = run_id
        self.app_url = app_url
        self.environ = dict(os.environ if environ is None else environ)
        self.on_case_done = on_case_done
        self.registry = ScriptRegistry(settings.scripts_dir)
        self.catalog = ScriptCatalog(self.registry, settings.script_auto_approve, self.environ)
        self.reporter = Reporter(settings)
        self._reachability: dict[str, str | None] = {}

    @property
    def browser(self) -> str:
        return self.settings.browser.value

    def run_plan(self, plan: TestPlan) -> ScriptRunReport:
        """Execute the approved script of every test case in the (already filtered) plan."""
        started = utc_now()
        results = []
        for case in plan.test_cases:
            result = self.run_case(plan, case)
            results.append(result)
            if self.on_case_done:
                self.on_case_done(result)
        return self.report(plan, results, started)

    def report(self, plan: TestPlan, results: list[ScriptCaseResult], started) -> ScriptRunReport:
        finished = utc_now()
        return ScriptRunReport(
            run_id=self.run_id,
            plan_id=plan.plan_id,
            plan_name=plan.suite.name,
            plan_source=plan.source_path,
            started_at=started,
            finished_at=finished,
            duration_ms=int((finished - started).total_seconds() * 1000),
            environment=self._environment(),
            summary=self._summary(results),
            results=results,
        )

    def run_case(self, plan: TestPlan, case: TestCase, require_approval: bool = True) -> ScriptCaseResult:
        started, clock = utc_now(), time.monotonic()
        app_url = self.app_url or plan.application_url
        result = ScriptCaseResult(
            run_id=self.run_id, plan_id=plan.plan_id, test_case_id=case.id, test_case_name=case.name or case.id,
            status=ScriptRunStatus.BLOCKED, started_at=started, app_url=app_url, browser=self.browser,
            headless=self.settings.headless, preconditions=plan.preconditions + case.preconditions,
            reproduction=ReproductionCheck(summary="not verified"),
        )
        try:
            script = self.catalog.approved_script(plan, case, require_approval)
        except ScriptBlocked as exc:
            status = ScriptRunStatus.ERROR if isinstance(exc, ScriptInvalid) else ScriptRunStatus.BLOCKED
            self._describe_script(result, exc.path, exc.version)
            return self._finish(result, clock, status, exc.reason)
        self._describe_script(result, script.path, script.version)
        result.warnings += script.warnings

        unreachable = self._unreachable(app_url) if app_url and self.settings.script_preflight else None
        if unreachable:
            return self._finish(result, clock, ScriptRunStatus.BLOCKED, unreachable)
        self._execute(plan, case, script, app_url, result)
        status, reason = result.status, result.reason
        result = self._finish(result, clock, status, reason)
        if status != ScriptRunStatus.BLOCKED:
            result.initial_execution = script.version.first_execution is None
            self.registry.record_execution(script.manifest, script.version, ScriptExecutionRecord(
                run_id=self.run_id, status=status, executed_at=started, duration_ms=result.duration_ms,
                report=str(self.reporter.script_report_path(self.run_id, plan.plan_id)),
            ))
        return result

    def _execute(self, plan: TestPlan, case: TestCase, script: ApprovedScript, app_url: str | None,
                 result: ScriptCaseResult) -> None:
        artifacts = (self.settings.script_runs_dir / self.run_id / safe_name(plan.plan_id) / safe_name(case.id)).resolve()
        artifacts.mkdir(parents=True, exist_ok=True)
        ini, junit = artifacts / "pytest.ini", artifacts / "junit.xml"
        result_file, log_file = artifacts / "result.json", artifacts / "execution.log"
        ini.write_text(PYTEST_INI, encoding="utf-8")

        env = {**self.environ, **script.supplied_env}
        env.update({
            "ZTR_RESULT_FILE": str(result_file),
            "ZTR_ARTIFACTS_DIR": str(artifacts),
            "ZTR_HEADLESS": "true" if self.settings.headless else "false",
            "ZTR_BROWSER": self.browser,
            "ZTR_TIMEOUT_MS": str(self.settings.default_timeout_ms),
            "ZTR_NAVIGATION_TIMEOUT_MS": str(self.settings.navigation_timeout_ms),
            "ZTR_TRACE": "true" if self.settings.script_trace else "false",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        })
        if app_url:
            env["ZTR_APP_URL"] = app_url
        profile = (self.settings.script_runs_dir / self.run_id / "browser-profile").resolve()
        profile.mkdir(parents=True, exist_ok=True)
        env["ZTR_BROWSER_PROFILE"] = str(profile)
        command = pytest_command(script.path.resolve(), ini, junit)
        process = run_isolated(command, env, artifacts, log_file, self.settings.script_timeout_s)

        redactor = Redactor(self._secrets(plan, case, script, env))
        for path in artifacts.iterdir():
            if path.suffix in TEXT_ARTIFACTS:
                _redact_file(path, redactor)
        raw = read_json(result_file)
        outcome = classify(raw, process, read_junit(junit), log_file, self.settings.script_timeout_s)
        source = load_source_execution(script.version.source_execution)
        steps, failures = build_steps(raw or {}, source)

        result.status, result.reason = outcome.status, redactor.text(outcome.reason)
        result.command = command
        result.exit_code = process.exit_code
        result.script_duration_ms = raw.get("duration_ms") if raw else None
        result.steps, result.assertion_failures = steps, failures
        result.screenshots = [s.screenshot for s in steps if s.screenshot]
        result.trace = raw.get("trace") if raw else None
        result.artifacts_dir, result.log_file, result.junit_file = str(artifacts), str(log_file), str(junit)
        result.result_file = str(result_file) if raw is not None else None
        result.reproduction = ReproductionCheck(
            source_run_id=script.version.source_run_id,
            source_execution=script.version.source_execution,
            ai_status=source.status.value if source else None,
            ai_duration_ms=source.duration_ms if source else None,
            summary="",
        )
        if source is None:
            result.warnings.append(f"the AI execution record {script.version.source_execution} was not found; "
                                   "steps are not compared with it")

    def _finish(self, result: ScriptCaseResult, clock: float, status: ScriptRunStatus,
                reason: str | None) -> ScriptCaseResult:
        result.status, result.reason = status, reason
        result.finished_at = utc_now()
        result.duration_ms = int((time.monotonic() - clock) * 1000)
        check = result.reproduction
        run = check.source_run_id or "?"
        if status == ScriptRunStatus.PASSED:
            ai = f"; AI execution {check.ai_duration_ms / 1000:.1f}s" if check.ai_duration_ms else ""
            script = (result.script_duration_ms or result.duration_ms) / 1000
            check.reproduced = True
            check.summary = f"reproduced the passed AI execution of run {run} without the AI agent (script {script:.1f}s{ai})"
        elif status == ScriptRunStatus.BLOCKED:
            check.reproduced = None
            check.summary = f"not verified: {reason}"
        else:
            check.reproduced = False
            check.summary = f"did not reproduce the passed AI execution of run {run}: {reason}"
        self._record_failure(result)
        return result

    def _record_failure(self, result: ScriptCaseResult) -> None:
        """Persist a failure track when the case did not pass (BLOCKED / FAILED / ERROR)."""
        if result.status == ScriptRunStatus.PASSED:
            return
        if not result.artifacts_dir:
            # Blocked before a case folder exists: create one so the failure is still tracked.
            case_dir = (
                self.settings.script_runs_dir / self.run_id / safe_name(result.plan_id) / safe_name(result.test_case_id)
            ).resolve()
            case_dir.mkdir(parents=True, exist_ok=True)
            result.artifacts_dir = str(case_dir)
        failure_path = write_case_failure(result)
        append_run_failure(self.settings.script_runs_dir / self.run_id, result)
        if failure_path and failure_path.as_posix() not in (result.screenshots or []):
            # Surface the track path in the terminal summary via warnings (not a generation warning).
            result.warnings.append(f"failure track: {failure_path}")

    @staticmethod
    def _describe_script(result: ScriptCaseResult, path: Path | None, version) -> None:
        if version is None:
            return
        result.script = str(path) if path else None
        result.script_version = version.version
        result.generator_version = version.generator_version
        result.script_sha256 = version.file_sha256
        result.reproduction.source_run_id = version.source_run_id
        result.reproduction.source_execution = version.source_execution

    def _secrets(self, plan: TestPlan, case: TestCase, script: ApprovedScript, env: Mapping[str, str]) -> dict[str, str]:
        secrets = {f"plan:{k}": e.reveal() for k, e in plan.effective_test_data(case).items() if e.sensitive and e.reveal()}
        for key, (env_var, default) in script.test_data.items():
            if default is None and env.get(env_var):
                secrets[f"env:{key}"] = env[env_var]
        return secrets

    def _unreachable(self, url: str) -> str | None:
        if url not in self._reachability:
            reason = None
            try:
                request = urllib.request.Request(url, headers={"User-Agent": "zero-touch-regression-preflight"})
                urllib.request.urlopen(request, timeout=PREFLIGHT_TIMEOUT_S).close()
            except urllib.error.HTTPError:
                pass  # the server answered
            except (urllib.error.URLError, OSError, ValueError) as exc:
                cause = getattr(exc, "reason", exc)
                reason = f"the application is not reachable at {url} ({cause}); start it or set the application URL"
            self._reachability[url] = reason
        return self._reachability[url]

    def _environment(self) -> dict:
        def version(package: str) -> str | None:
            try:
                return metadata.version(package)
            except metadata.PackageNotFoundError:
                return None

        return {
            "engine_version": __version__,
            "runner": "pytest",
            "pytest_version": version("pytest"),
            "playwright_version": version("playwright"),
            "python_version": sys.version.split()[0],
            "platform": sys.platform,
            "browser": self.browser,
            "headless": self.settings.headless,
            "timeout_ms": self.settings.default_timeout_ms,
            "navigation_timeout_ms": self.settings.navigation_timeout_ms,
            "script_timeout_s": self.settings.script_timeout_s,
            "auto_approve": self.settings.script_auto_approve,
            "trace_on_failure": self.settings.script_trace,
            "app_url_override": self.app_url,
        }

    @staticmethod
    def _summary(results: list[ScriptCaseResult]) -> ScriptRunSummary:
        summary = ScriptRunSummary(total=len(results))
        for r in results:
            field = r.status.value.lower()
            setattr(summary, field, getattr(summary, field) + 1)
            if r.reproduction.reproduced is True:
                summary.reproduced += 1
            elif r.reproduction.reproduced is False:
                summary.not_reproduced += 1
            else:
                summary.not_verified += 1
        return summary


def _redact_file(path: Path, redactor: Redactor) -> None:
    if not redactor.values or not path.is_file():
        return
    text = path.read_text(encoding="utf-8", errors="replace")
    redacted = redactor.text(text)
    if redacted != text:
        path.write_text(redacted, encoding="utf-8")
