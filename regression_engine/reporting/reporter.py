"""Reporting.

Writes reports as JSON to `output/reports/` (the format Zero Touch consumes
back) and prints short summaries to the terminal. The Playwright execution
report is never rewritten by recovery; recovery has its own report.

    output/reports/playwright_<run_id>_<plan_id>.json   Playwright execution of generated scripts
    output/reports/recovery_<recovery_id>_<plan_id>.json  failure analysis and self-healing of failed scripts
    output/reports/regression_<run_id>.json             the whole run (main execution controller)
"""

from pathlib import Path

from regression_engine.config import Settings
from regression_engine.models import (
    CaseRecovery,
    RecoveryReport,
    RegressionReport,
    ScriptCaseResult,
    ScriptRunReport,
    ScriptRunStatus,
)
from regression_engine.utils import safe_name, write_json


class Reporter:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def script_report_path(self, run_id: str, plan_id: str) -> Path:
        return self.settings.reports_dir / f"playwright_{safe_name(run_id)}_{safe_name(plan_id)}.json"

    def write_json(self, report: ScriptRunReport | RecoveryReport | RegressionReport) -> Path:
        """Persist the report as JSON and return its path."""
        if isinstance(report, ScriptRunReport):
            path = self.script_report_path(report.run_id, report.plan_id)
        elif isinstance(report, RecoveryReport):
            path = self.settings.reports_dir / f"recovery_{safe_name(report.recovery_id)}_{safe_name(report.plan_id)}.json"
        else:
            path = self.settings.reports_dir / f"regression_{safe_name(report.run_id)}.json"
        write_json(path, report.model_dump(mode="json"))
        return path

    @staticmethod
    def print_regression(report: RegressionReport, path: Path | None = None) -> None:
        from regression_engine.utils import format_duration

        print(f"\n{'=' * 78}\nRegression run {report.run_id}: final result "
              f"({format_duration(report.duration_ms)})\n{'=' * 78}")
        for plan_run in report.plans:
            name = f"{plan_run.plan_id}: {plan_run.plan_name}" if plan_run.plan_id else plan_run.source
            print(f"\n{name}")
            if plan_run.error:
                print(f"  [ERROR       ] {plan_run.error}")
            for case in plan_run.cases:
                previous = f"  (previously {case.previous_status.value})" if case.previous_status else ""
                print(f"  [{case.status.value:<12}] {case.test_case_id} {case.test_case_name}{previous}")
                if case.reason:
                    print(f"                 {case.reason}")
                for outcome in case.expected_results:
                    mark = {True: "met", False: "NOT MET", None: "unverified"}[outcome.met]
                    took = f" ({outcome.duration_ms / 1000:.1f}s)" if outcome.duration_ms else ""
                    actual = " ".join((outcome.actual or "-").split())
                    print(f"                 [{mark}] {outcome.step_id}{took} expected: {outcome.expected}")
                    print(f"                          actual: {actual[:300]}{'...' if len(actual) > 300 else ''}")
                if case.error_log:
                    print(f"                 traceback: {case.error_log}")
            for label, value in (("Playwright report", plan_run.playwright_report),
                                 ("Recovery report", plan_run.recovery_report)):
                if value:
                    print(f"  {label}: {value}")
        s = report.summary
        counts = ", ".join(f"{n} {label}" for label, n in (
            ("PASSED", s.passed), ("RECOVERED", s.recovered), ("FAILED", s.failed), ("NEEDS_REVIEW", s.needs_review),
            ("BLOCKED", s.blocked), ("ERROR", s.error)) if n)
        print(f"\nSummary: {s.total} test case(s) in {s.plans} plan(s): {counts or 'none'}")
        preserved = report.script_versions
        print(f"Plans preserved: {'yes' if all(p.plan_unchanged is not False for p in report.plans) else 'NO'}; "
              f"earlier script versions preserved: {'yes' if preserved.preserved else 'NO'} ({preserved.checked} checked)")
        for warning in report.warnings:
            print(f"warning: {warning}")
        if path:
            print(f"Report:  {path}")
        if report.excel_file:
            print(f"Excel:   {report.excel_file}")
        print(f"History: {report.history_file}")

    @staticmethod
    def print_case(result: ScriptCaseResult) -> None:
        version = f" v{result.script_version}" if result.script_version else ""
        print(f"\n=== {result.plan_id} / {result.test_case_id}: {result.test_case_name} ===")
        if result.script:
            print(f"  script{version}: {result.script}" + ("  (initial execution)" if result.initial_execution else ""))
        for step in result.steps:
            print(f"  [{step.status.value:7}] {step.step_id} {step.description} ({step.duration_ms / 1000:.1f}s)")
            if step.status.value in ("FAILED", "ERROR"):
                print(f"            {step.actual_result}")
        from regression_engine.utils import format_duration

        line = f"  => {result.status.value} in {format_duration(result.duration_ms)}"
        if result.script_duration_ms is not None:
            line += f" (script {format_duration(result.script_duration_ms)})"
        print(line)
        if result.reason:
            print(f"  reason: {result.reason}")
        check = result.reproduction
        if check.reproduced is True:
            print(f"  reproduction: {check.summary}")
        else:
            verdict = "not verified" if check.reproduced is None else "NOT reproduced"
            print(f"  reproduction: {verdict} (passed AI execution: run {check.source_run_id or '-'})")
        if result.assertion_failures:
            print("  assertion failures:")
            for failure in result.assertion_failures:
                print(f"    - {failure.step_id}: {failure.message}")
                if failure.details:
                    first = failure.details.splitlines()[0].strip()
                    print(f"      {first[:240]}{'...' if len(first) > 240 else ''}")
        for warning in result.warnings:
            print(f"  warning: {warning}")
        for shot in result.screenshots:
            print(f"  screenshot: {shot}")
        if result.trace:
            print(f"  trace: {result.trace}  (open with: playwright show-trace <file>)")
        if result.log_file:
            print(f"  log: {result.log_file}")
        if result.status != ScriptRunStatus.PASSED and result.artifacts_dir:
            print(f"  failure track: {Path(result.artifacts_dir) / 'failure.json'}")

    @staticmethod
    def print_summary(report: ScriptRunReport, path: Path | None = None) -> None:
        """Print a concise pass/fail summary to stdout."""
        s = report.summary
        counts = ", ".join(f"{n} {status.value}" for status, n in (
            (ScriptRunStatus.PASSED, s.passed), (ScriptRunStatus.FAILED, s.failed),
            (ScriptRunStatus.BLOCKED, s.blocked), (ScriptRunStatus.ERROR, s.error)) if n)
        from regression_engine.utils import format_duration

        print(f"\nSummary [{report.plan_id}]: {s.total} test case(s): {counts or 'none'}")
        print(f"Total time: {format_duration(report.duration_ms)}")
        print(f"Reproduced the AI execution: {s.reproduced}, not reproduced: {s.not_reproduced}, "
              f"not verified: {s.not_verified}")
        failed = [r for r in report.results if r.status != ScriptRunStatus.PASSED]
        if failed:
            print(f"Failure tracks: {len(failed)} (see each case's failure.json and the run's failures.jsonl)")
            for r in failed:
                where = f"{r.artifacts_dir}/failure.json" if r.artifacts_dir else "(no artifacts dir)"
                print(f"  - {r.test_case_id} [{r.status.value}]: {where}")
        if path:
            print(f"Report: {path}")

    @staticmethod
    def print_recovery(result: CaseRecovery) -> None:
        print(f"\n--- Recovery of {result.test_case_id}: {result.final_status.value} ---")
        print(f"  original failure: {result.original_failure.status.value} at {result.original_failure.step_id or '?'}: "
              f"{result.original_failure.reason}")
        for attempt in result.attempts:
            analysis = attempt.analysis
            ai = (f"{analysis.classification.value} ({analysis.confidence}): {analysis.summary}" if analysis
                  else f"no analysis: {attempt.analysis_error}")
            print(f"  attempt {attempt.attempt}: AI analysis: {ai}")
            if attempt.investigation:
                inv = attempt.investigation
                print(f"             AI agent re-execution: {inv.status}"
                      + (f" (failed at {inv.failed_step_id})" if inv.failed_step_id else ""))
            correction = attempt.correction
            if correction and correction.new_version and correction.generation_status == "generated":
                print(f"             correction: v{correction.previous_version} -> v{correction.new_version}, "
                      f"changed steps: {', '.join(correction.changed_steps) or 'none'}")
                for change in correction.locator_changes:
                    print(f"               {change.step_id}: {' | '.join(change.before) or '-'}  ->  "
                          f"{' | '.join(change.after) or '-'}")
            if attempt.execution:
                print(f"             re-execution: {attempt.execution.status.value}")
            print(f"             => {attempt.classification.value}: {attempt.decision}")
        if result.expected_results_validated:
            print(f"  validated expected results: {len(result.expected_results_validated)}")

    @staticmethod
    def print_recovery_summary(report: RecoveryReport, path: Path | None = None) -> None:
        s = report.summary
        print(f"\nRecovery [{report.plan_id}] with {report.llm}: {s.total} failed test case(s): "
              f"{s.recovered} RECOVERED, {s.failed} FAILED, {s.needs_review} NEEDS_REVIEW")
        if path:
            print(f"Recovery report: {path}")
