"""AI recovery (self-healing) of failed generated Playwright scripts.

For each failed (FAILED or ERROR) script execution, at most two attempts:

1. Preserve the failed execution's logs and artifacts (`original_failure/`).
2. Collect the evidence (failed step, error, screenshot, page state, the
   plan's original expected results, the step's code and locators) and ask
   the configured AI model for its analysis (`analysis.failure_analyzer`).
3. Investigate with the same AI model and browser agent used for the initial
   execution: the agent executes the test case again, independently, with a
   brief about the failure, and verifies every expected result itself.
4. Decide from what the agent observed, not from the analysis alone:
   - the agent also finds an expected result not met: application defect.
     The script is not changed; the test case is FAILED;
   - the agent cannot perform the step or the investigation does not
     complete: no correction (NEEDS_REVIEW, or another attempt after an
     agent error);
   - the agent passes: the application behaves as expected, so the failure is
     in the automation. A corrected script is generated from the agent's new
     execution evidence (fresh, verified locators; assertions derived from the
     plan's unchanged expected results) and saved as a new version.
5. Re-execute the corrected script. The test case is RECOVERED only when it
   PASSES, every original expected result was asserted and validated, no
   expected result lost its assertions, and the version is approved. A
   correction that fails validation is withdrawn (kept in the history, never
   executed) and its failure is the input of the next attempt.

When no validated correction is found the test case is NEEDS_REVIEW. Expected
results are never changed and failed assertions are never ignored.
"""

import asyncio
import difflib
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from regression_engine.agent import AIBrowserAgent
from regression_engine.analysis.failure_analyzer import (
    AnalysisError,
    FailureAnalyzer,
    FailureEvidence,
    collect_evidence,
    failed_step,
    load_locator_map,
    plan_expected_results,
    render_prompt,
    step_locators,
)
from regression_engine.codegen import PlaywrightScriptGenerator
from regression_engine.codegen.registry import ScriptRegistry
from regression_engine.config import Settings
from regression_engine.execution import ScriptRunner
from regression_engine.execution.catalog import script_step_functions
from regression_engine.models import (
    AUTOMATION_ISSUES,
    MAX_RECOVERY_ATTEMPTS,
    AgentInvestigation,
    CaseRecovery,
    FailureClassification,
    GenerationResult,
    GenerationStatus,
    LocatorChange,
    OriginalFailure,
    RecoveryAttempt,
    RecoveryLink,
    RecoveryReport,
    RecoveryStatus,
    RecoverySummary,
    ScriptCaseResult,
    ScriptCorrection,
    ScriptRunStatus,
    ScriptVersion,
    Status,
    TestCase,
    TestCaseResult,
    TestPlan,
    TestCaseSelectionError,
)
from regression_engine.redaction import Redactor
from regression_engine.utils import safe_name, utc_now, write_json

RECOVERABLE = {ScriptRunStatus.FAILED, ScriptRunStatus.ERROR}


@dataclass
class _Outcome:
    status: RecoveryStatus
    reason: str
    execution: ScriptCaseResult | None = None
    validated: list[str] | None = None


class RecoveryEngine:
    def __init__(
        self,
        settings: Settings,
        llm: Any,
        recovery_id: str,
        environ: dict[str, str] | None = None,
        app_url: str | None = None,
        on_progress: Callable[[str], None] | None = None,
        agent_factory: Callable[[str], Any] | None = None,
        analyzer: FailureAnalyzer | None = None,
    ) -> None:
        self.settings = settings
        self.llm = llm
        self.recovery_id = recovery_id
        self.environ = environ
        self.app_url = app_url
        self.max_attempts = min(settings.max_recovery_attempts, MAX_RECOVERY_ATTEMPTS)
        self.say = on_progress or (lambda text: None)
        self.analyzer = analyzer or FailureAnalyzer(llm, settings.step_timeout_s)
        self.agent_factory = agent_factory or (lambda run_id: AIBrowserAgent(settings, llm, run_id))
        self.generator = PlaywrightScriptGenerator(settings)
        self.script_llm = None
        self.script_llm_name = ""
        self.registry = ScriptRegistry(settings.scripts_dir)

    @property
    def llm_name(self) -> str:
        return f"{self.settings.llm_provider.value}:{self.settings.llm_model}"

    async def recover_plan(self, plan: TestPlan, failures: list[ScriptCaseResult],
                           source_report: str | None = None) -> RecoveryReport:
        started = utc_now()
        results = []
        for failure in failures:
            if failure.status not in RECOVERABLE:
                continue
            try:
                case = plan.get_test_case(failure.test_case_id)
            except TestCaseSelectionError:
                continue
            results.append(await self.recover_case(plan, case, failure))
        return self.report(plan, results, started, source_report)

    def report(self, plan: TestPlan, results: list[CaseRecovery], started, source_report: str | None = None) -> RecoveryReport:
        summary = RecoverySummary(total=len(results))
        for r in results:
            field = r.final_status.value.lower()
            setattr(summary, field, getattr(summary, field) + 1)
        finished = utc_now()
        return RecoveryReport(
            recovery_id=self.recovery_id, plan_id=plan.plan_id, plan_name=plan.suite.name, source_report=source_report,
            llm=self.llm_name, max_attempts=self.max_attempts, started_at=started, finished_at=finished,
            duration_ms=int((finished - started).total_seconds() * 1000), summary=summary, results=results,
        )

    async def recover_case(self, plan: TestPlan, case: TestCase, failure: ScriptCaseResult) -> CaseRecovery:
        started, clock = utc_now(), time.monotonic()
        if self.app_url:
            plan = plan.model_copy(update={"application_url": self.app_url})
        case_dir = self.settings.recovery_dir / self.recovery_id / safe_name(plan.plan_id) / safe_name(case.id)
        case_dir.mkdir(parents=True, exist_ok=True)
        redactor = self._redactor(plan, case)
        original = self._preserve(failure, case, case_dir / "original_failure", redactor)
        self.say(f"script broke for {case.id}: {failure.status.value} at {original.step_id or '?'}. "
                 f"Error context captured. Regenerating from that context and the recorded metadata "
                 f"(up to {self.max_attempts} attempt(s), {self.llm_name}), then re-executing the updated script.")

        attempts: list[RecoveryAttempt] = []
        current, outcome = failure, None
        for number in range(1, self.max_attempts + 1):
            attempt, outcome, next_failure = await self._attempt(number, plan, case, current, case_dir, redactor)
            attempts.append(attempt)
            self.say(f"attempt {number}: {attempt.classification.value}: {attempt.decision}")
            if outcome:
                break
            current = next_failure or current
        if outcome is None:
            outcome = _Outcome(RecoveryStatus.NEEDS_REVIEW,
                               f"no validated correction after {len(attempts)} recovery attempt(s); last: {attempts[-1].decision}")

        analysis = next((a.analysis for a in reversed(attempts) if a.analysis), None)
        correction = next((a.correction for a in reversed(attempts)
                           if a.correction and a.correction.generation_status == GenerationStatus.GENERATED.value), None)
        return CaseRecovery(
            recovery_id=self.recovery_id, plan_id=plan.plan_id, test_case_id=case.id, test_case_name=case.name or case.id,
            original_failure=original,
            classification=attempts[-1].classification,
            ai_analysis=analysis,
            suggested_correction=analysis.suggested_correction if analysis else None,
            updated_script=correction,
            attempts=attempts,
            final_status=outcome.status,
            final_reason=outcome.reason,
            final_execution=outcome.execution,
            expected_results_validated=outcome.validated or [],
            started_at=started, finished_at=utc_now(), duration_ms=int((time.monotonic() - clock) * 1000),
        )

    # ------------------------------------------------------------------
    # One attempt
    # ------------------------------------------------------------------

    async def _attempt(self, number: int, plan: TestPlan, case: TestCase, failure: ScriptCaseResult, case_dir: Path,
                       redactor: Redactor) -> tuple[RecoveryAttempt, _Outcome | None, ScriptCaseResult | None]:
        started, clock = utc_now(), time.monotonic()
        directory = case_dir / f"attempt_{number}"
        directory.mkdir(parents=True, exist_ok=True)
        step = failed_step(failure)
        attempt = RecoveryAttempt(attempt=number, started_at=started, failure_run_id=failure.run_id,
                                  failure_step_id=step.step_id if step else None,
                                  failure_reason=redactor.text(failure.reason), artifacts_dir=str(directory))

        def done(outcome: _Outcome | None, next_failure: ScriptCaseResult | None = None):
            attempt.finished_at = utc_now()
            attempt.duration_ms = int((time.monotonic() - clock) * 1000)
            write_json(directory / "attempt.json", attempt.model_dump(mode="json"))
            return attempt, outcome, next_failure

        # Evidence and AI analysis
        evidence = collect_evidence(plan, case, failure, redactor)
        attempt.signals = evidence.signals
        write_json(directory / "evidence.json", evidence.to_json())
        (directory / "analysis_prompt.md").write_text(render_prompt(evidence), encoding="utf-8")
        self.say(f"attempt {number}: asking {self.llm_name} to analyse the failure")
        try:
            attempt.analysis, attempt.analysis_usage = await self.analyzer.analyze(evidence)
        except AnalysisError as exc:
            attempt.analysis_error = redactor.text(str(exc))
        analysis = attempt.analysis
        attempt.classification = analysis.classification if analysis else FailureClassification.UNKNOWN

        # Investigation by the AI browser agent
        self.say(f"attempt {number}: the AI browser agent re-executes {case.id} to investigate")
        attempt.investigation, execution = await self._investigate(number, plan, case, evidence)
        investigation = attempt.investigation

        if execution is None or execution.status == Status.ERROR:
            attempt.decision = f"The AI agent could not complete the investigation: {investigation.error}"
            return done(None, failure)

        if execution.status != Status.PASSED:
            step_id = investigation.failed_step_id
            if investigation.expected_result_met is False or (
                    analysis and analysis.classification == FailureClassification.APPLICATION_DEFECT):
                attempt.classification = FailureClassification.APPLICATION_DEFECT
                attempt.decision = (
                    f"Application defect: executing the test case independently, the AI agent also found step "
                    f"{step_id} not meeting its expected result ({investigation.focus_step_actual_result}). "
                    "The script was not changed."
                )
                return done(_Outcome(RecoveryStatus.FAILED, attempt.decision))
            attempt.decision = (
                f"The AI agent could not complete step {step_id} either ({investigation.error or investigation.focus_step_actual_result}); "
                "the cause could not be confirmed. The script was not changed."
            )
            if number < self.max_attempts:
                return done(None, failure)
            return done(_Outcome(RecoveryStatus.NEEDS_REVIEW, attempt.decision))

        # The agent passed: the application meets the expected results; the failure is in the automation.
        previous = self._version(plan, case, failure.script_version)
        suspected = analysis.classification if analysis and analysis.classification in AUTOMATION_ISSUES \
            else FailureClassification.UNKNOWN
        link = RecoveryLink(recovery_id=self.recovery_id, replaces_version=failure.script_version or 0,
                            failed_run_id=failure.run_id, failed_step_id=attempt.failure_step_id,
                            classification=suspected)
        generation = await self._generate(plan, case, Path(execution.artifacts_dir), execution, link)
        attempt.correction = self._correction(generation, plan, case, previous, execution, directory)
        attempt.classification = self._automation_cause(analysis, attempt.correction, attempt.failure_step_id)
        runner = ScriptRunner(self.settings, f"{self.recovery_id}-a{number}", app_url=self.app_url, environ=self.environ)

        if generation.status == GenerationStatus.GENERATED and previous and not attempt.correction.changed_steps:
            # only configuration constants (application URL, timeout) differ: not a correction
            manifest = self.registry.existing(plan.plan_id, case.id)
            self.registry.withdraw(manifest, manifest.latest,
                                   f"recovery {self.recovery_id}: no step differs from v{previous.version}")
            attempt.correction.generation_status = GenerationStatus.UNCHANGED.value
            attempt.correction.reason = (f"v{generation.version} changed no step of v{previous.version} and was "
                                         "withdrawn")
            generation = generation.model_copy(update={"status": GenerationStatus.UNCHANGED})

        if generation.status == GenerationStatus.UNCHANGED:
            self.say(f"attempt {number}: the agent's execution produced the same script; re-executing it")
            rerun = await asyncio.to_thread(runner.run_case, plan, case)
            attempt.execution = rerun
            if rerun.status == ScriptRunStatus.PASSED:
                attempt.classification = FailureClassification.TIMING
                attempt.decision = (
                    "The AI agent passed and produced an identical script, which then passed on re-execution: the "
                    "failure was intermittent (timing or browser state). No deterministic correction was found."
                )
            else:
                attempt.decision = (
                    "The AI agent passed but produced an identical script, which failed again "
                    f"({rerun.reason}); the difference is not in the script (check test data, environment and "
                    "browser state)."
                )
            if rerun.status != ScriptRunStatus.PASSED and number < self.max_attempts:
                return done(None, rerun)
            return done(_Outcome(RecoveryStatus.NEEDS_REVIEW, attempt.decision, rerun))

        if generation.status != GenerationStatus.GENERATED:
            attempt.decision = f"No corrected script could be generated from the agent's execution: {generation.reason}"
            if number < self.max_attempts:
                return done(None, failure)
            return done(_Outcome(RecoveryStatus.NEEDS_REVIEW, attempt.decision))

        manifest = self.registry.existing(plan.plan_id, case.id)
        new_version = manifest.latest
        weakened = self._weakened(case, previous, new_version)
        if weakened:
            self.registry.withdraw(manifest, new_version, f"recovery {self.recovery_id}: {weakened}")
            attempt.decision = f"The corrected script v{new_version.version} was withdrawn: {weakened}"
            if number < self.max_attempts:
                return done(None, failure)
            return done(_Outcome(RecoveryStatus.NEEDS_REVIEW, attempt.decision))

        self.say(f"attempt {number}: re-executing corrected script v{new_version.version}")
        rerun = await asyncio.to_thread(runner.run_case, plan, case, False)
        attempt.execution = rerun
        if rerun.status != ScriptRunStatus.PASSED:
            manifest = self.registry.existing(plan.plan_id, case.id)
            self.registry.withdraw(manifest, manifest.latest,
                                   f"recovery {self.recovery_id}: failed validation: {rerun.status.value}: {rerun.reason}")
            attempt.decision = (f"The corrected script v{new_version.version} failed validation ({rerun.status.value}: "
                                f"{rerun.reason}) and was withdrawn.")
            if rerun.status == ScriptRunStatus.BLOCKED:
                return done(_Outcome(RecoveryStatus.NEEDS_REVIEW, attempt.decision, rerun))
            return done(None, rerun)

        validated, missing = self._validated(case, rerun, new_version)
        if missing:
            attempt.decision = (f"The corrected script v{new_version.version} passed, but these expected results were "
                                f"not validated: {'; '.join(missing)}. It is kept for review.")
            return done(_Outcome(RecoveryStatus.NEEDS_REVIEW, attempt.decision, rerun, validated))
        if not new_version.is_approved(self.settings.script_auto_approve):
            attempt.decision = (f"The corrected script v{new_version.version} passed and validated every expected "
                                f"result; approve it to use it (python main.py approve --case {case.id}).")
            return done(_Outcome(RecoveryStatus.NEEDS_REVIEW, attempt.decision, rerun, validated))
        attempt.decision = (f"Corrected script v{new_version.version} passed and validated all {len(validated)} "
                            "original expected result(s).")
        return done(_Outcome(RecoveryStatus.RECOVERED, attempt.decision, rerun, validated))

    # ------------------------------------------------------------------
    # Investigation
    # ------------------------------------------------------------------

    async def _generate(self, plan: TestPlan, case: TestCase, case_dir: Path, execution: TestCaseResult, link: RecoveryLink):
        from regression_engine.codegen.generate import generate_script, uses_script_model

        if uses_script_model(self.settings) and self.script_llm is None:
            from regression_engine.agent.llm_provider import create_script_llm, describe_script_llm

            self.script_llm = create_script_llm(self.settings)
            self.script_llm_name = describe_script_llm(self.settings)
        return await generate_script(
            self.settings, plan, case, case_dir, execution, recovery=link,
            llm=self.script_llm, llm_name=self.script_llm_name,
        )

    async def _investigate(self, number: int, plan: TestPlan, case: TestCase,
                           evidence: FailureEvidence) -> tuple[AgentInvestigation, TestCaseResult | None]:
        run_id = f"{self.recovery_id}-a{number}"
        clock = time.monotonic()
        try:
            execution = await self.agent_factory(run_id).execute(plan, case, investigation=investigation_brief(evidence))
        except Exception as exc:
            return AgentInvestigation(run_id=run_id, status="error", error=f"{type(exc).__name__}: {exc}",
                                      duration_ms=int((time.monotonic() - clock) * 1000)), None
        steps = {s.step_id: s for s in execution.step_results}
        first_bad = next((s for s in execution.step_results if s.status != Status.PASSED), None)
        focus = first_bad or steps.get(evidence.step_id or "")
        checks = focus.checks if focus else []
        met = False if any(c.met is False for c in checks) else (True if checks and all(c.met for c in checks) else None)
        if focus is None and evidence.step_id == "EXPECTED":
            met = False if any(c.met is False for c in execution.expected_results) else None
        execution_file = Path(execution.artifacts_dir) / "execution.json" if execution.artifacts_dir else None
        return AgentInvestigation(
            run_id=run_id,
            status=execution.status.value,
            execution=str(execution_file) if execution_file else None,
            failed_step_id=first_bad.step_id if first_bad else None,
            focus_step_status=focus.status.value if focus else None,
            focus_step_actual_result=focus.actual_result if focus else None,
            expected_result_met=met,
            error=(first_bad.error if first_bad else None) or execution.error,
            duration_ms=int((time.monotonic() - clock) * 1000),
        ), execution

    # ------------------------------------------------------------------
    # Corrections and validation
    # ------------------------------------------------------------------

    def _version(self, plan: TestPlan, case: TestCase, number: int | None) -> ScriptVersion | None:
        manifest = self.registry.manifest(plan.plan_id, case.id, case.name or case.id)
        return next((v for v in manifest.versions if v.version == number), None)

    def _correction(self, generation: GenerationResult, plan: TestPlan, case: TestCase, previous: ScriptVersion | None,
                    execution: TestCaseResult, directory: Path) -> ScriptCorrection:
        correction = ScriptCorrection(generation_status=generation.status.value, reason=generation.reason,
                                      previous_version=previous.version if previous else None,
                                      new_version=generation.version, script=generation.script_path)
        if generation.status != GenerationStatus.GENERATED or previous is None:
            return correction
        old_path = self.registry.case_dir(plan.plan_id, case.id) / previous.file
        old = script_step_functions(old_path.read_text(encoding="utf-8")) if old_path.is_file() else {}
        new = script_step_functions(Path(generation.script_path).read_text(encoding="utf-8"))
        diff = []
        for step_id in dict.fromkeys([*old, *new]):
            if old.get(step_id) != new.get(step_id):
                correction.changed_steps.append(step_id)
                diff += difflib.unified_diff((old.get(step_id) or "").splitlines(), (new.get(step_id) or "").splitlines(),
                                             f"v{previous.version} {step_id}", f"v{generation.version} {step_id}", lineterm="")
        old_map = load_locator_map(Path(previous.source_execution).parent / "locators.json")
        new_map = load_locator_map(Path(execution.artifacts_dir) / "locators.json")
        for s in case.steps:
            before, after = step_locators(old_map, s.id), step_locators(new_map, s.id)
            if before != after:
                correction.locator_changes.append(LocatorChange(step_id=s.id, before=before, after=after))
        if diff:
            correction.diff = "\n".join(diff)
            correction.diff_file = str(directory / "script.diff")
            (directory / "script.diff").write_text(correction.diff + "\n", encoding="utf-8")
        return correction

    @staticmethod
    def _automation_cause(analysis, correction: ScriptCorrection, step_id: str | None) -> FailureClassification:
        if any(c.step_id == step_id for c in correction.locator_changes):
            return FailureClassification.LOCATOR_CHANGE
        if analysis and analysis.classification in AUTOMATION_ISSUES:
            return analysis.classification
        if correction.locator_changes:
            return FailureClassification.LOCATOR_CHANGE
        return FailureClassification.UNKNOWN

    @staticmethod
    def _weakened(case: TestCase, previous: ScriptVersion | None, new: ScriptVersion) -> str | None:
        """Why the new version would weaken the test: changed expected results or lost assertions."""
        planned = [r for s in case.steps for r in plan_expected_results(case, s.id)] + list(case.expected_results)
        if sorted(c.expected for c in new.expected_results) != sorted(planned):
            return "its expected results differ from the test plan's"
        if previous is None:
            return None
        asserted = {(c.step_id, c.expected) for c in new.expected_results if c.assertions}
        lost = [c.expected for c in previous.expected_results if c.assertions and (c.step_id, c.expected) not in asserted]
        return f"it no longer asserts: {'; '.join(lost)}" if lost else None

    @staticmethod
    def _validated(case: TestCase, rerun: ScriptCaseResult, version: ScriptVersion) -> tuple[list[str], list[str]]:
        planned = [(s.id, s.expected_result) for s in case.steps if s.expected_result]
        planned += [("EXPECTED", r) for r in case.expected_results]
        passed = {(s.step_id, r) for s in rerun.steps if s.status.value == "PASSED" for r in s.expected_results}
        asserted = {(c.step_id or "EXPECTED", c.expected) for c in version.expected_results if c.assertions}
        ok = {key for key in planned if key in passed and key in asserted}
        return [key[1] for key in planned if key in ok], [key[1] for key in planned if key not in ok]

    # ------------------------------------------------------------------

    def _preserve(self, failure: ScriptCaseResult, case: TestCase, directory: Path, redactor: Redactor) -> OriginalFailure:
        step = failed_step(failure)
        preserved = None
        if failure.artifacts_dir and Path(failure.artifacts_dir).is_dir():
            shutil.copytree(failure.artifacts_dir, directory / "artifacts", dirs_exist_ok=True)
            preserved = str(directory / "artifacts")
        directory.mkdir(parents=True, exist_ok=True)
        write_json(directory / "execution_result.json", failure.model_dump(mode="json"))
        return OriginalFailure(
            run_id=failure.run_id,
            status=failure.status,
            reason=redactor.text(failure.reason),
            step_id=step.step_id if step else None,
            step_description=step.description if step else None,
            expected_results=plan_expected_results(case, step.step_id if step else None),
            error=redactor.text(step.error) if step else None,
            assertion=next((a for a in failure.assertion_failures if step and a.step_id == step.step_id), None),
            screenshot=step.screenshot if step else None,
            dom_snapshot=step.dom_snapshot if step else None,
            script=failure.script,
            script_version=failure.script_version,
            log_file=failure.log_file,
            preserved_dir=preserved,
        )

    def _redactor(self, plan: TestPlan, case: TestCase) -> Redactor:
        secrets = {}
        environ = self.environ if self.environ is not None else {}
        for key, entry in plan.effective_test_data(case).items():
            if entry.sensitive and entry.reveal():
                secrets[f"plan:{key}"] = entry.reveal()
            if entry.sensitive and entry.env_var and environ.get(entry.env_var):
                secrets[f"env:{key}"] = environ[entry.env_var]
        return Redactor(secrets)


def investigation_brief(evidence: FailureEvidence) -> str:
    where = f"step {evidence.step_id} ({evidence.step_description})" if evidence.step_id else "an unidentified step"
    error = (evidence.error or evidence.reason or "no error message").strip().splitlines()[0]
    return (
        f"A Playwright regression script generated from an earlier passing execution of this test case failed at "
        f"{where}. Playwright reported: {error}\n"
        f"Execute the test case again exactly as written, one step at a time, following every rule. Pay close "
        f"attention to {where}: perform it the way a user would, then report precisely what the application shows "
        "and whether its expected result is met. If the application does not behave as expected, report the step "
        "as failed; do not work around it and do not reinterpret the expected result."
    )
