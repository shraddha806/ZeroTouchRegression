"""Main execution controller: the whole regression workflow in one run.

    1. plan reading            the Zero Touch test plans (never modified; a copy is kept per run)
    2. plan validation         an invalid plan blocks its test cases
    per test case:
    3. AI browser execution    the AI agent executes the test case as written
    4. DOM capture             page state after each step (done during 3)
    5. locator identification  ranked, verified locators per element (done during 3)
    6. script generation       Playwright script from the passed AI execution (new version or unchanged)
    7. script validation       approved, unmodified, up to date with the plan, test data available, compiles
    8. Playwright execution    the script on its own, in its own pytest process and browser
    9. failure classification  rule-based suspected cause of a failed script
    10. AI recovery            analysis and self-healing with the same LLM and browser agent
    11. final result           one status per test case, history entry, reports

Every stage of every test case is recorded (status, timing, summary,
details, artifacts). A test case's stages run inside its own error
boundary: an unexpected error marks that test case ERROR (traceback saved)
and the suite goes on with the next one.

    output/pipeline/<run_id>/status.json           live status, rewritten after every stage
    output/pipeline/<run_id>/plans/                byte-for-byte copies of the plans as executed
    output/pipeline/<run_id>/<plan>/<case>/error.log  traceback of an unexpected error
    output/history/executions.jsonl                one line per test case per run (append-only)
    output/reports/regression_<run_id>.json        the final execution report
    output/reports/playwright_<run_id>_<plan>.json   Playwright execution (per plan)
    output/reports/recovery_rec-<run_id>_<plan>.json failure analysis and self-healing (per plan)
"""

import asyncio
import hashlib
import os
import shutil
import sys
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from regression_engine import __version__
from regression_engine.analysis.failure_analyzer import collect_evidence, load_locator_map
from regression_engine.codegen.registry import ScriptRegistry
from regression_engine.config import Settings
from regression_engine.execution.catalog import ScriptBlocked, ScriptCatalog, ScriptInvalid
from regression_engine.history import ExecutionHistory
from regression_engine.models import (
    CASE_STAGES,
    CaseRecovery,
    CaseRun,
    CaseStatus,
    ExpectedResultOutcome,
    FailureClassification,
    GenerationStatus,
    HistoryEntry,
    PipelineStage,
    PlanRun,
    RecoveryStatus,
    RegressionReport,
    RegressionSummary,
    ScriptCaseResult,
    ScriptRunStatus,
    StageRecord,
    StageStatus,
    Status,
    TestCase,
    TestCaseResult,
    TestPlan,
)
from regression_engine.redaction import Redactor
from regression_engine.reporting import Reporter
from regression_engine.test_plan import TestPlanReader, TestPlanReadError, TestPlanValidator, select_test_cases
from regression_engine.utils import safe_name, utc_now, write_json

RECOVERY_TO_CASE = {
    RecoveryStatus.RECOVERED: CaseStatus.RECOVERED,
    RecoveryStatus.FAILED: CaseStatus.FAILED,
    RecoveryStatus.NEEDS_REVIEW: CaseStatus.NEEDS_REVIEW,
}
AI_TO_CASE = {Status.FAILED: CaseStatus.FAILED, Status.SKIPPED: CaseStatus.BLOCKED}


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def suspected_cause(failure: ScriptCaseResult, signals: list[str]) -> FailureClassification:
    """Rule-based first classification of a failed script; AI recovery confirms or overrides it."""
    text = " ".join(signals)
    if "could not be reached" in text:
        return FailureClassification.ENVIRONMENT
    if any(s in text for s in ("timed out waiting for an element", "not in the page's accessibility tree",
                               "matched more than one element")):
        return FailureClassification.LOCATOR_CHANGE
    if "did not appear" in text or "closed unexpectedly" in text:
        return FailureClassification.BROWSER_STATE
    if failure.status == ScriptRunStatus.FAILED:
        return FailureClassification.APPLICATION_DEFECT
    return FailureClassification.UNKNOWN


class _Exit(Exception):
    """Ends a test case's stages with its final status."""

    def __init__(self, status: CaseStatus, reason: str, skipped: str) -> None:
        super().__init__(reason)
        self.status, self.reason, self.skipped = status, reason, skipped


class RegressionPipeline:
    def __init__(
        self,
        settings: Settings,
        llm: Any,
        run_id: str,
        *,
        environ: dict[str, str] | None = None,
        app_url: str | None = None,
        recover: bool | None = None,
        ai_only: bool = False,
        llm_name: str | None = None,
        options: dict[str, Any] | None = None,
        agent: Any = None,
        on_progress: Callable[[str], None] | None = None,
        on_step_update: Callable | None = None,
        on_script_done: Callable[[ScriptCaseResult], None] | None = None,
        on_recovery_done: Callable[[CaseRecovery], None] | None = None,
    ) -> None:
        from regression_engine.agent import AIBrowserAgent
        from regression_engine.codegen import PlaywrightScriptGenerator
        from regression_engine.execution import ScriptRunner
        from regression_engine.recovery import RecoveryEngine

        self.settings = settings
        self.run_id = run_id
        self.environ = dict(os.environ if environ is None else environ)
        self.app_url = app_url
        self.recover = settings.auto_recovery if recover is None else recover
        self.ai_only = ai_only
        self.say = on_progress or (lambda text: None)
        self.on_script_done = on_script_done
        self.on_recovery_done = on_recovery_done

        self.agent = agent or AIBrowserAgent(settings, llm, run_id, on_step_update=on_step_update)
        if getattr(self.agent, "profile_dir", None) is None and hasattr(self.agent, "profile_dir"):
            self.agent.profile_dir = settings.runs_dir / run_id / "browser-profile"
        self.base_run_id = run_id
        self.script_llm = None
        self.script_llm_name = ""
        self.generator = PlaywrightScriptGenerator(settings)
        self.registry = ScriptRegistry(settings.scripts_dir)
        self.catalog = ScriptCatalog(self.registry, settings.script_auto_approve, self.environ)
        self.runner = ScriptRunner(settings, run_id, app_url=app_url, environ=self.environ)
        self.recovery = RecoveryEngine(settings, llm, f"rec-{run_id}", environ=self.environ, app_url=app_url,
                                       on_progress=lambda text: self.say(f"    [recovery] {text}"))
        self.history = ExecutionHistory(settings.history_dir)
        self.reporter = Reporter(settings)
        self.run_dir = settings.pipeline_dir / run_id
        self.status_file = self.run_dir / "status.json"
        self.excel_file = settings.reports_dir / f"regression_{safe_name(run_id)}.xlsx"
        self.report = RegressionReport(
            run_id=run_id, started_at=utc_now(), llm=llm_name or self.recovery.llm_name, options=options or {},
            environment=self._environment(), history_file=str(self.history.path), status_file=str(self.status_file),
            excel_file=str(self.excel_file),
        )

    # ------------------------------------------------------------------
    # Suite
    # ------------------------------------------------------------------

    async def run(self, source: Path | None = None, case_ids: list[str] | None = None,
                  tags: list[str] | None = None) -> RegressionReport:
        """Run the whole workflow for every selected test case. Raises only for an unusable selection."""
        clock = time.monotonic()
        self.settings.ensure_output_dirs()
        (self.run_dir / "plans").mkdir(parents=True, exist_ok=True)
        scripts_before = self._script_files()

        reader = TestPlanReader(self.settings, env=self.environ)
        paths = reader.discover(source)
        loaded: list[tuple[PlanRun, TestPlan | None]] = []
        for index, path in enumerate(paths, 1):
            plan_run = PlanRun(source=str(path))
            self.report.plans.append(plan_run)
            loaded.append((plan_run, self._read(reader, path, index, plan_run)))

        plans = [p for _, p in loaded if p is not None]
        selected = {p.source_path: p for p in select_test_cases(plans, case_ids, tags)} if plans else {}
        for plan_run, plan in loaded:
            if plan is not None and plan.source_path not in selected:
                self.report.plans.remove(plan_run)  # no selected test case in this plan

        for plan_run, plan in loaded:
            if plan is None or plan.source_path not in selected:
                continue
            plan = selected[plan.source_path]
            if self.app_url:
                plan = plan.model_copy(update={"application_url": self.app_url})
            try:
                await self._run_plan(plan, plan_run)
            except Exception as exc:  # reports could not be written etc.; the other plans still run
                plan_run.error = f"{type(exc).__name__}: {exc}"
                self.report.warnings.append(f"plan {plan.plan_id}: unexpected error: {plan_run.error}")

        self._check_preservation(scripts_before)
        self.report.finished = True
        self.report.finished_at = utc_now()
        self.report.duration_ms = int((time.monotonic() - clock) * 1000)
        self._write_excel(final=True)
        self._save_status()
        return self.report

    def write_report(self) -> Path:
        return self.reporter.write_json(self.report)

    # ------------------------------------------------------------------
    # Plan level: stages 1 and 2
    # ------------------------------------------------------------------

    def _read(self, reader: TestPlanReader, path: Path, index: int, plan_run: PlanRun) -> TestPlan | None:
        with self._stage(plan_run, PipelineStage.PLAN_READING) as stage:
            try:
                plan_run.source_sha256 = file_sha256(path)
                copy = self.run_dir / "plans" / f"{index:02d}_{path.name}"
                shutil.copyfile(path, copy)
                plan_run.preserved_copy = str(copy)
                plan = reader.read(path)
            except (TestPlanReadError, OSError) as exc:
                stage.status, stage.summary = StageStatus.FAILED, getattr(exc, "message", None) or str(exc)
                plan_run.error = stage.summary
                self.say(f"\n[ERROR] {path}: {stage.summary}")
                return None
            plan_run.plan_id, plan_run.plan_name = plan.plan_id, plan.suite.name
            stage.summary = f"{len(plan.test_cases)} test case(s) read; the plan file is not modified"
            stage.details = {"plan_id": plan.plan_id, "test_cases": len(plan.test_cases),
                             "application_url": plan.application_url}
            stage.artifacts = [plan_run.preserved_copy]
            return plan

    async def _run_plan(self, plan: TestPlan, plan_run: PlanRun) -> None:
        plan_started = utc_now()
        self.say(f"\n##### {plan.plan_id}: {plan.suite.name}  ({len(plan.test_cases)} test case(s), {plan.source_path})")
        with self._stage(plan_run, PipelineStage.PLAN_VALIDATION) as stage:
            validation = TestPlanValidator().validate(plan)
            plan_run.validation_issues = validation.issues
            stage.details = {"errors": len(validation.errors), "warnings": len(validation.warnings)}
            if validation.is_valid:
                stage.summary = f"valid ({len(validation.warnings)} warning(s))"
            else:
                stage.status = StageStatus.FAILED
                stage.summary = f"{len(validation.errors)} error(s): " + "; ".join(
                    f"{i.path}: {i.message}" for i in validation.errors)
            self.say(f"  plan validation: {stage.summary}")

        plan_run.cases = [self._new_case(plan, case) for case in plan.test_cases]
        self._save_status()
        if not validation.is_valid:
            for case_run in plan_run.cases:
                self._finish(plan, case_run, CaseStatus.BLOCKED, "the test plan failed validation; fix it in Zero Touch",
                             "the test plan failed validation")
            return

        script_results: list[ScriptCaseResult] = []
        recoveries: list[CaseRecovery] = []
        for case, case_run in zip(plan.test_cases, plan_run.cases):
            await self._run_case(plan, case, case_run, script_results, recoveries)

        if script_results:
            path = self.reporter.write_json(self.runner.report(plan, script_results, plan_started))
            plan_run.playwright_report = str(path)
        if recoveries:
            report = self.recovery.report(plan, recoveries, plan_started, plan_run.playwright_report)
            plan_run.recovery_report = str(self.reporter.write_json(report))
        self._save_status()

    # ------------------------------------------------------------------
    # Test case level: stages 3 to 11
    # ------------------------------------------------------------------

    def _new_case(self, plan: TestPlan, case: TestCase) -> CaseRun:
        return CaseRun(plan_id=plan.plan_id, test_case_id=case.id, test_case_name=case.name or case.id,
                       previous_status=self.history.last_status(plan.plan_id, case.id),
                       stages=[StageRecord(stage=s) for s in CASE_STAGES])

    async def _execute_ai(self, plan: TestPlan, case: TestCase) -> TestCaseResult:
        last: TestCaseResult | None = None
        for attempt in range(1, self.settings.ai_max_attempts + 1):
            self.agent.run_id = self.base_run_id if attempt == 1 else f"{self.base_run_id}-r{attempt}"
            if attempt > 1:
                self.say(f"  AI execution attempt {attempt}/{self.settings.ai_max_attempts}")
            last = await self.agent.execute(plan, case)
            from regression_engine.reporting.console import print_ai_result

            print_ai_result(last)
            if last.status == Status.PASSED:
                return last
            if attempt < self.settings.ai_max_attempts:
                self.say(f"  AI execution did not pass; retrying ({attempt}/{self.settings.ai_max_attempts})")
        assert last is not None
        return last

    async def _generate(self, plan: TestPlan, case: TestCase, case_dir: Path, execution: TestCaseResult):
        from regression_engine.codegen.generate import generate_script, uses_script_model

        if uses_script_model(self.settings) and self.script_llm is None:
            from regression_engine.agent.llm_provider import create_script_llm, describe_script_llm

            self.script_llm = create_script_llm(self.settings)
            self.script_llm_name = describe_script_llm(self.settings)
            self.say(f"  script generation model: {self.script_llm_name}")
        return await generate_script(
            self.settings, plan, case, case_dir, execution, llm=self.script_llm, llm_name=self.script_llm_name,
        )

    async def _run_case(self, plan: TestPlan, case: TestCase, case_run: CaseRun,
                        script_results: list[ScriptCaseResult], recoveries: list[CaseRecovery]) -> None:
        self.say(f"\n=== {plan.plan_id} / {case.id}: {case.name} ===")
        case_run.status, case_run.started_at = CaseStatus.RUNNING, utc_now()
        try:
            await self._stages(plan, case, case_run, script_results, recoveries)
        except _Exit as done:
            self._finish(plan, case_run, done.status, done.reason, done.skipped)
        except Exception as exc:  # an unexpected error ends this test case only
            stage = case_run.current_stage.value if case_run.current_stage else "?"
            redactor = self._redactor(plan, case)
            log = self.run_dir / safe_name(plan.plan_id) / safe_name(case.id) / "error.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(redactor.text(traceback.format_exc()), encoding="utf-8")
            case_run.error_log = str(log)
            reason = redactor.text(f"unexpected error in {stage}: {type(exc).__name__}: {exc}")
            self._finish(plan, case_run, CaseStatus.ERROR, reason, f"not run after the unexpected error in {stage}")

    async def _stages(self, plan: TestPlan, case: TestCase, case_run: CaseRun,
                      script_results: list[ScriptCaseResult], recoveries: list[CaseRecovery]) -> None:
        # 3. AI browser execution (4 and 5 happen during it)
        with self._stage(case_run, PipelineStage.AI_EXECUTION) as stage:
            result: TestCaseResult = await self._execute_ai(plan, case)
            case_run.ai_run_id, case_run.ai_status = result.run_id, result.status.value
            execution_file = Path(result.artifacts_dir) / "execution.json" if result.artifacts_dir else None
            case_run.ai_execution = str(execution_file) if execution_file else None
            case_run.expected_results = self._expected_outcomes(result)
            passed = sum(1 for s in result.step_results if s.status == Status.PASSED)
            stage.details = {
                "status": result.status.value, "steps_passed": f"{passed}/{len(result.step_results)}",
                "expected_results": [{"expected": c.expected, "met": c.met} for c in result.expected_results],
                "duration_ms": result.duration_ms, "usage": result.usage,
            }
            stage.artifacts = [str(execution_file)] if execution_file else []
            if result.status == Status.PASSED:
                stage.summary = f"passed: {passed} step(s) and every expected result verified by the AI agent"
            else:
                stage.status, stage.summary = StageStatus.FAILED, f"{result.status.value}: {self._ai_problem(result)}"

        def artifact(relative: str) -> str:
            return str(Path(result.artifacts_dir) / relative) if result.artifacts_dir else relative

        # 4. DOM capture
        with self._stage(case_run, PipelineStage.DOM_CAPTURE) as stage:
            snapshots = [artifact(s.dom_snapshot) for s in result.step_results if s.dom_snapshot]
            stage.details = {"snapshots": len(snapshots), "enabled": self.settings.dom_snapshots}
            stage.artifacts = snapshots
            if not self.settings.dom_snapshots:
                stage.status, stage.summary = StageStatus.SKIPPED, "disabled (ZTR_DOM_SNAPSHOTS=false)"
            elif snapshots:
                stage.summary = f"page state captured after {len(snapshots)} step(s) (no input values)"
            else:
                stage.status, stage.summary = StageStatus.SKIPPED, "no page state was captured"

        # 5. Locator identification
        with self._stage(case_run, PipelineStage.LOCATOR_IDENTIFICATION) as stage:
            locators_file = artifact(result.locators_file) if result.locators_file else None
            locators = load_locator_map(Path(locators_file)) if locators_file else None
            if locators is None:
                stage.status, stage.summary = StageStatus.SKIPPED, "no locators were recorded"
            else:
                case_run.locators_file = locators_file
                review = sorted(ref for ref, e in locators.elements.items() if e.needs_review)
                unique = sum(1 for e in locators.elements.values() if e.recommended and e.recommended.unique)
                stage.details = {"elements": len(locators.elements), "unique_recommended": unique,
                                 "needs_review": review,
                                 "steps_with_elements": sum(1 for s in result.step_results if s.element_refs)}
                stage.artifacts = [locators_file]
                stage.summary = (f"{len(locators.elements)} element(s), {unique} with a unique recommended locator"
                                 + (f", {len(review)} to review" if review else ""))

        if result.status != Status.PASSED:
            raise _Exit(AI_TO_CASE.get(result.status, CaseStatus.ERROR),
                        f"AI execution {result.status.value}: {self._ai_problem(result)}",
                        "AI-only run (--ai-only)" if self.ai_only else
                        "no Playwright script is generated for a test case that did not pass AI execution")
        if self.ai_only:
            raise _Exit(CaseStatus.PASSED, "AI execution passed: every step and expected result verified by the AI "
                        "agent (AI-only run: no Playwright script)", "AI-only run (--ai-only)")

        # 6. Playwright script generation
        with self._stage(case_run, PipelineStage.SCRIPT_GENERATION) as stage:
            generation = await self._generate(plan, case, Path(result.artifacts_dir), result)
            result.generated_script_path = generation.script_path
            stage.details = {"status": generation.status.value, "version": generation.version,
                             "assertion_counts": generation.assertion_counts,
                             "review_required": generation.review_required, "warnings": generation.warnings}
            stage.artifacts = [generation.script_path] if generation.script_path else []
            if generation.status == GenerationStatus.GENERATED:
                stage.summary = f"script v{generation.version} generated (earlier versions kept)"
            elif generation.status == GenerationStatus.UNCHANGED:
                stage.summary = f"script v{generation.version} unchanged; confirmed by this execution"
            else:
                stage.status, stage.summary = StageStatus.FAILED, f"{generation.status.value}: {generation.reason}"
        if generation.status not in (GenerationStatus.GENERATED, GenerationStatus.UNCHANGED):
            raise _Exit(CaseStatus.NEEDS_REVIEW, f"no Playwright script could be generated: {generation.reason}",
                        "no script to execute")
        case_run.script, case_run.script_version = generation.script_path, generation.version

        # 7. Script validation
        with self._stage(case_run, PipelineStage.SCRIPT_VALIDATION) as stage:
            try:
                # A script generated in this run is executed even when review flags remain.
                # Later `run-scripts` still requires approval.
                approved = self.catalog.approved_script(plan, case, require_approval=False)
                compile(approved.path.read_text(encoding="utf-8"), str(approved.path), "exec")
            except ScriptBlocked as exc:
                stage.status, stage.summary = StageStatus.FAILED, exc.reason
                status = CaseStatus.ERROR if isinstance(exc, ScriptInvalid) else CaseStatus.BLOCKED
                raise _Exit(status, f"script validation: {exc.reason}", "the script did not pass validation") from None
            except SyntaxError as exc:
                stage.status, stage.summary = StageStatus.FAILED, f"the script does not compile: {exc}"
                raise _Exit(CaseStatus.ERROR, stage.summary, "the script did not pass validation") from None
            version = approved.version
            stage.details = {
                "version": version.version,
                "approved_by": version.approval.approved_by if version.approval else "automatic (nothing flagged for review)",
                "file_hash_verified": version.file_sha256 is not None,
                "plan_unchanged_since_generation": True,
                "test_data_env": sorted(env for env, _ in approved.test_data.values()),
                "warnings": approved.warnings,
            }
            stage.artifacts = [str(approved.path)]
            review = "review flags remain" if version.review_required and not version.approval else "approved"
            stage.summary = (f"v{version.version} {review}, unmodified, up to date with the plan, "
                             "test data available, compiles")

        # 8. Playwright execution
        with self._stage(case_run, PipelineStage.PLAYWRIGHT_EXECUTION) as stage:
            # This run generated the script. Execute it even when review flags remain,
            # so a failed script can be regenerated by the same model instead of stopping.
            failure = await asyncio.to_thread(self.runner.run_case, plan, case, False)
            script_results.append(failure)
            if self.on_script_done:
                self.on_script_done(failure)
            case_run.playwright_status, case_run.playwright_reason = failure.status, failure.reason
            case_run.playwright_artifacts = failure.artifacts_dir
            passed = sum(1 for s in failure.steps if s.status.value == "PASSED")
            stage.details = {"status": failure.status.value, "reason": failure.reason, "script_version": failure.script_version,
                             "steps_passed": f"{passed}/{len(failure.steps)}", "duration_ms": failure.duration_ms,
                             "script_duration_ms": failure.script_duration_ms,
                             "reproduced_ai_execution": failure.reproduction.reproduced}
            stage.artifacts = [p for p in (failure.log_file, *failure.screenshots, failure.trace) if p]
            if failure.status == ScriptRunStatus.PASSED:
                stage.summary = "passed: every step and assertion"
            else:
                stage.status, stage.summary = StageStatus.FAILED, f"{failure.status.value}: {failure.reason}"
        if failure.status == ScriptRunStatus.PASSED:
            raise _Exit(CaseStatus.PASSED, f"Playwright script v{failure.script_version} passed and validated "
                        "every expected result; it reproduced the AI execution", "the script passed")
        if failure.status == ScriptRunStatus.BLOCKED:
            raise _Exit(CaseStatus.BLOCKED, f"Playwright execution blocked: {failure.reason}", "the script did not run")

        # 9. Failure classification (rule-based; confirmed or overridden by AI recovery)
        with self._stage(case_run, PipelineStage.FAILURE_CLASSIFICATION) as stage:
            evidence = collect_evidence(plan, case, failure, self._redactor(plan, case))
            suspected = suspected_cause(failure, evidence.signals)
            case_run.failure_classification, case_run.failure_classified_by = suspected, "rules"
            stage.details = {"script_status": failure.status.value, "failed_step": evidence.step_id,
                             "signals": evidence.signals, "suspected": suspected.value}
            stage.summary = (f"script broke: {failure.status.value} at {evidence.step_id or '?'}. "
                             f"Error context captured. Suspected {suspected.value} (rule-based, not a verdict)")

        # 10. AI recovery
        if not self.recover:
            status = CaseStatus.FAILED if failure.status == ScriptRunStatus.FAILED else CaseStatus.ERROR
            raise _Exit(status, f"Playwright {failure.status.value}: {failure.reason} (automatic recovery is off)",
                        "automatic recovery is off (ZTR_AUTO_RECOVERY=false or --no-recover)")
        with self._stage(case_run, PipelineStage.AI_RECOVERY) as stage:
            recovery = await self.recovery.recover_case(plan, case, failure)
            recoveries.append(recovery)
            if self.on_recovery_done:
                self.on_recovery_done(recovery)
            case_run.recovery_status = recovery.final_status
            case_run.failure_classification, case_run.failure_classified_by = recovery.classification, "ai_recovery"
            if recovery.final_status == RecoveryStatus.RECOVERED and recovery.final_execution:
                case_run.recovered_script_version = recovery.final_execution.script_version
            analysis = recovery.ai_analysis
            stage.details = {
                "final_status": recovery.final_status.value, "attempts": len(recovery.attempts),
                "classification": recovery.classification.value,
                "ai_analysis": analysis.summary if analysis else None,
                "suggested_correction": recovery.suggested_correction,
                "corrected_version": recovery.updated_script.new_version if recovery.updated_script else None,
                "expected_results_validated": len(recovery.expected_results_validated),
            }
            stage.artifacts = [str(self.settings.recovery_dir / self.recovery.recovery_id / safe_name(plan.plan_id)
                                   / safe_name(case.id))]
            stage.summary = f"{recovery.final_status.value}: {recovery.final_reason}"
        raise _Exit(RECOVERY_TO_CASE[recovery.final_status], recovery.final_reason, "")

    # ------------------------------------------------------------------
    # Stage bookkeeping, final result, history
    # ------------------------------------------------------------------

    @contextmanager
    def _stage(self, owner: CaseRun | PlanRun, stage: PipelineStage) -> Iterator[StageRecord]:
        record = next((s for s in owner.stages if s.stage == stage), None)
        if record is None:
            record = StageRecord(stage=stage)
            owner.stages.append(record)
        record.status, record.started_at = StageStatus.RUNNING, utc_now()
        if isinstance(owner, CaseRun):
            owner.current_stage = stage
        clock = time.monotonic()
        self._save_status()
        try:
            yield record
        except _Exit:
            raise
        except Exception as exc:
            record.status, record.error = StageStatus.ERROR, f"{type(exc).__name__}: {exc}"
            raise
        finally:
            if record.status == StageStatus.RUNNING:
                record.status = StageStatus.COMPLETED
            record.finished_at = utc_now()
            record.duration_ms = int((time.monotonic() - clock) * 1000)
            if isinstance(owner, CaseRun):
                self.say(f"  {stage.value:<24} {record.status.value:<9} {record.summary or record.error or ''}")
            self._save_status()

    def _finish(self, plan: TestPlan, case_run: CaseRun, status: CaseStatus, reason: str, skipped: str) -> None:
        for record in case_run.stages:
            if record.status == StageStatus.PENDING and record.stage != PipelineStage.FINAL_RESULT:
                record.status, record.summary = StageStatus.SKIPPED, skipped or None
        with self._stage(case_run, PipelineStage.FINAL_RESULT) as stage:
            case_run.status, case_run.reason = status, reason
            case_run.finished_at = utc_now()
            if case_run.started_at:
                case_run.duration_ms = int((case_run.finished_at - case_run.started_at).total_seconds() * 1000)
            stage.summary = f"{status.value}: {reason}"
            stage.details = {"previous_status": case_run.previous_status.value if case_run.previous_status else None}
            self.history.append(HistoryEntry(
                run_id=self.run_id, recorded_at=case_run.finished_at, plan_id=plan.plan_id, plan_source=plan.source_path,
                test_case_id=case_run.test_case_id, test_case_name=case_run.test_case_name, status=status,
                reason=reason, previous_status=case_run.previous_status, duration_ms=case_run.duration_ms,
                ai_status=case_run.ai_status, playwright_status=case_run.playwright_status,
                script_version=case_run.recovered_script_version or case_run.script_version,
                recovery_status=case_run.recovery_status, failure_classification=case_run.failure_classification,
                report=str(self.settings.reports_dir / f"regression_{safe_name(self.run_id)}.json"),
            ))
        case_run.current_stage = None
        self._save_status()
        self._write_excel()

    def _write_excel(self, final: bool = False) -> None:
        """Rewrite the Excel sheet; an open (locked) file is retried later, or saved under another name at the end."""
        from regression_engine.reporting.excel import write_excel

        path = Path(self.report.excel_file)
        try:
            write_excel(self.report, path)
        except PermissionError:
            if not final:
                self.say(f"  (Excel sheet {path.name} is open in another program; it will be updated later)")
                return
            path = path.with_name(f"{path.stem}_{time.strftime('%H%M%S')}.xlsx")
            write_excel(self.report, path)
            self.report.excel_file = str(path)
            self.report.warnings.append(f"the Excel sheet was open in another program; saved as {path.name}")
        except Exception as exc:  # the sheet is a convenience: never fail the run for it
            self.report.warnings.append(f"Excel sheet not written: {type(exc).__name__}: {exc}")

    def _save_status(self) -> None:
        summary = RegressionSummary(plans=len(self.report.plans))
        for plan_run in self.report.plans:
            for case_run in plan_run.cases:
                summary.total += 1
                field = case_run.status.value.lower()
                if hasattr(summary, field):
                    setattr(summary, field, getattr(summary, field) + 1)
        self.report.summary = summary
        try:
            write_json(self.status_file, self.report.model_dump(mode="json"))
        except OSError as exc:  # live status is informative only
            if not any("status file" in w for w in self.report.warnings):
                self.report.warnings.append(f"status file could not be written: {exc}")

    # ------------------------------------------------------------------
    # Preservation checks
    # ------------------------------------------------------------------

    def _script_files(self) -> dict[Path, str]:
        root = self.settings.scripts_dir
        return {p: file_sha256(p) for p in root.rglob("*.py")} if root.is_dir() else {}

    def _check_preservation(self, before: dict[Path, str]) -> None:
        check = self.report.script_versions
        check.checked = len(before)
        for path, digest in before.items():
            if not path.is_file():
                check.problems.append(f"{path} no longer exists")
            elif file_sha256(path) != digest:
                check.problems.append(f"{path} was modified during the run")
        check.preserved = not check.problems
        for plan_run in self.report.plans:
            if plan_run.source_sha256:
                path = Path(plan_run.source)
                plan_run.plan_unchanged = path.is_file() and file_sha256(path) == plan_run.source_sha256
                if not plan_run.plan_unchanged:
                    self.report.warnings.append(f"the test plan {path} changed during the run; "
                                                f"the executed copy is {plan_run.preserved_copy}")
        self.report.warnings += [f"script versions: {p}" for p in check.problems]

    # ------------------------------------------------------------------

    @staticmethod
    def _expected_outcomes(result: TestCaseResult) -> list[ExpectedResultOutcome]:
        outcomes = []
        for step in [*result.setup_step_results, *result.step_results]:
            if step.checks:
                outcomes += [ExpectedResultOutcome(step_id=step.step_id, expected=c.expected, actual=c.actual or step.actual_result,
                                                   met=c.met, duration_ms=step.duration_ms) for c in step.checks]
                if step.status in (Status.FAILED, Status.ERROR) and not any(c.met is False for c in step.checks):
                    # the step failed for a reason that is not one of its checks: show it as its own row
                    outcomes.append(ExpectedResultOutcome(
                        step_id=step.step_id, expected="The step is performed as written in the plan",
                        actual=step.error or step.actual_result, met=False, duration_ms=step.duration_ms))
            elif step.expected_result:
                met = {Status.PASSED: True, Status.FAILED: False}.get(step.status)
                outcomes.append(ExpectedResultOutcome(step_id=step.step_id, expected=step.expected_result,
                                                      actual=step.actual_result or step.error, met=met,
                                                      duration_ms=step.duration_ms))
        outcomes += [ExpectedResultOutcome(step_id="EXPECTED", expected=c.expected, actual=c.actual, met=c.met)
                     for c in result.expected_results]
        return outcomes

    @staticmethod
    def _ai_problem(result: TestCaseResult) -> str:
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

    def _redactor(self, plan: TestPlan, case: TestCase) -> Redactor:
        secrets = {}
        for key, entry in plan.effective_test_data(case).items():
            if entry.sensitive and entry.reveal():
                secrets[f"plan:{key}"] = entry.reveal()
            if entry.sensitive and entry.env_var and self.environ.get(entry.env_var):
                secrets[f"env:{key}"] = self.environ[entry.env_var]
        return Redactor(secrets)

    def _environment(self) -> dict[str, Any]:
        return {
            "engine_version": __version__,
            "python_version": sys.version.split()[0],
            "platform": sys.platform,
            "browser": self.settings.browser.value,
            "headless": self.settings.headless,
            "app_url_override": self.app_url,
            "auto_recovery": self.recover,
            "ai_only": self.ai_only,
            "max_recovery_attempts": self.recovery.max_attempts,
            "script_auto_approve": self.settings.script_auto_approve,
            "output_dir": str(self.settings.output_dir),
        }
