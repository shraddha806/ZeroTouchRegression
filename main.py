"""Command-line entry point for the Zero Touch Regression Engine.

Usage:
    python main.py --plan PLAN [--case ID ...] [--tag TAG ...] [--headed] [--browser NAME] [--app-url URL] [--no-recover]
        (the complete workflow; same as `python main.py run`)
    python main.py validate [PLAN] [--case ID ...] [--tag TAG ...]
    python main.py inspect  [PLAN] [--case ID ...] [--tag TAG ...] [--format text|json|prompt]
    python main.py execute  [PLAN] [--case ID ...] [--tag TAG ...] [--headed] [--no-scripts]
    python main.py generate [PLAN] [--case ID ...] [--tag TAG ...] [--run RUN_ID] [--model]
    python main.py run-scripts [PLAN] [--case ID ...] [--tag TAG ...] [--headed] [--browser NAME] [--app-url URL] [--recover]
        (plain Playwright, no AI; writes output/reports/playwright_<run_id>.xlsx)
    python main.py recover  [PLAN] [--case ID ...] [--tag TAG ...] [--report FILE] [--headed] [--app-url URL]
    python main.py approve  [PLAN] (--case ID ... | --tag TAG ... | --all) [--by NAME] [--note TEXT]
    python main.py run      [PLAN | --plan PLAN] [--case ID ...] [--tag TAG ...] [--headed] [--browser NAME] [--app-url URL] [--no-recover]
    python main.py history  [PLAN] [--case ID ...] [--tag TAG ...] [--limit N]
    python main.py config

PLAN is a plan file, a file name inside the test plans directory, or a
directory. It defaults to the whole test plans directory (ZTR_TEST_PLANS_DIR).
"""

import argparse
import asyncio
import json
import logging
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from regression_engine import __version__
from regression_engine.config import get_settings
from regression_engine.models import (
    GenerationResult,
    GenerationStatus,
    RecoveryReport,
    ScriptCaseResult,
    ScriptRunReport,
    ScriptRunStatus,
    Status,
    StepResult,
    TestCaseResult,
    TestCaseSelectionError,
    TestPlan,
)
from regression_engine.test_plan import (
    TestPlanReader,
    TestPlanReadError,
    TestPlanValidator,
    ValidationResult,
    build_agent_task,
    select_test_cases,
)
from regression_engine.utils import safe_name

EXIT_OK, EXIT_FAILED, EXIT_NOT_IMPLEMENTED = 0, 1, 2


def add_plan_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("plan", type=Path, nargs="?", help="Plan file, plan name or directory (default: test plans dir).")
    parser.add_argument("--case", dest="case_ids", action="append", metavar="ID", help="Only this test case ID (repeatable).")
    parser.add_argument("--tag", dest="tags", action="append", metavar="TAG", help="Only test cases with this tag (repeatable).")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ztr",
        description="Zero Touch Regression Engine - AI-driven browser regression from JSON test plans.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    add_plan_arguments(sub.add_parser("validate", help="Check test plans for missing or ambiguous information."))

    inspect = sub.add_parser("inspect", help="Show the parsed test plan (sensitive values masked).")
    add_plan_arguments(inspect)
    inspect.add_argument("--format", choices=("text", "json", "prompt"), default="text",
                         help="text summary, normalized JSON, or the AI agent prompt per test case.")

    execute = sub.add_parser("execute", help="Execute test cases in a real browser with the AI agent.")
    add_plan_arguments(execute)
    execute.add_argument("--headed", action="store_true", help="Show the browser window.")
    execute.add_argument("--no-scripts", action="store_true", help="Do not generate Playwright scripts for passed test cases.")

    generate = sub.add_parser("generate", help="Generate Playwright scripts from earlier AI executions.")
    add_plan_arguments(generate)
    generate.add_argument("--run", dest="run_id", metavar="RUN_ID",
                          help="Use this run (default: the most recent run of each test case).")
    generate.add_argument("--model", action="store_true",
                          help="Generate the Playwright script with the configured AI model from captured artifacts "
                               "(DOM, locators, screenshots) instead of the rule-based generator.")

    run = sub.add_parser("run", help="The complete workflow: AI execution, script generation, Playwright execution, "
                                     "failure classification, AI recovery and the final report (default command).")
    add_plan_arguments(run)
    run.add_argument("--plan", dest="plan_option", type=Path, metavar="PLAN", help="Same as the PLAN argument.")
    run.add_argument("--headed", action="store_true", help="Show the browser windows.")
    run.add_argument("--browser", choices=("chromium", "firefox", "webkit"), help="Browser (default: ZTR_BROWSER).")
    run.add_argument("--app-url", help="Run against this application URL instead of the plan's.")
    run.add_argument("--no-recover", action="store_true",
                     help="Do not analyse and self-heal failed scripts (default: ZTR_AUTO_RECOVERY).")
    run.add_argument("--ai-only", action="store_true",
                     help="Stop after AI execution (with DOM capture and locators): no Playwright script, execution or "
                          "recovery. For plans whose expected results only an AI can judge (e.g. chatbot answers).")

    excel = sub.add_parser("excel", help="Write the Excel result sheet of a run (also works while the run is in progress).")
    excel.add_argument("source", type=Path, nargs="?",
                       help="regression_<run>.json, pipeline/<run>/status.json or playwright_<run>_<plan>.json "
                            "(default: the most recent complete-workflow run).")

    history = sub.add_parser("history", help="Show the execution history of test cases.")
    add_plan_arguments(history)
    history.add_argument("--limit", type=int, default=10, help="Most recent entries per test case (default: 10).")

    scripts = sub.add_parser("run-scripts", aliases=["rerun"],
                             help="Execute the approved generated Playwright scripts with pytest (no AI agent).")
    add_plan_arguments(scripts)
    scripts.add_argument("--headed", action="store_true", help="Show the browser window.")
    scripts.add_argument("--browser", choices=("chromium", "firefox", "webkit"), help="Browser (default: ZTR_BROWSER).")
    scripts.add_argument("--app-url", help="Run against this application URL instead of the plan's.")
    scripts.add_argument("--recover", action="store_true",
                         help="Analyse and self-heal failed scripts with the AI model (default: no AI is used).")
    scripts.add_argument("--no-recover", action="store_true", help=argparse.SUPPRESS)

    recover = sub.add_parser("recover", help="Analyse and self-heal the failed scripts of a Playwright execution report.")
    add_plan_arguments(recover)
    recover.add_argument("--report", type=Path, help="Playwright execution report (default: the latest one per plan).")
    recover.add_argument("--headed", action="store_true", help="Show the browser windows.")
    recover.add_argument("--app-url", help="Run against this application URL instead of the plan's.")

    approve = sub.add_parser("approve", help="Approve the latest generated script of test cases for execution.")
    add_plan_arguments(approve)
    approve.add_argument("--all", action="store_true", help="Approve every selected test case (no --case/--tag needed).")
    approve.add_argument("--by", help="Approver name (default: the current user).")
    approve.add_argument("--note", help="Why the script is approved, e.g. what was reviewed.")

    sub.add_parser("config", help="Print the effective configuration (secrets masked).")
    return parser


def load_plans(args: argparse.Namespace) -> tuple[list[TestPlan], bool]:
    """Read and filter plans. Returns the plans and whether any file failed to load."""
    outcomes = TestPlanReader(get_settings()).read_all(args.plan)
    failed = False
    for outcome in outcomes:
        if outcome.error:
            failed = True
            print(f"[ERROR] {outcome.path}: {outcome.error}")
    plans = [o.plan for o in outcomes if o.plan is not None]
    return select_test_cases(plans, args.case_ids, args.tags), failed


def print_validation(result: ValidationResult) -> None:
    status = "VALID" if result.is_valid else "INVALID"
    print(f"\n{result.source_path} [{result.plan_id}]: {status} "
          f"({len(result.errors)} error(s), {len(result.warnings)} warning(s))")
    for issue in result.issues:
        print(f"  [{issue.severity.value.upper():7}] {issue.path}: {issue.message}")


def validate_plans(plans: list[TestPlan]) -> bool:
    validator = TestPlanValidator()
    all_valid = True
    for plan in plans:
        result = validator.validate(plan)
        print_validation(result)
        all_valid = all_valid and result.is_valid
    return all_valid


def cmd_validate(args: argparse.Namespace) -> int:
    plans, read_failed = load_plans(args)
    valid = validate_plans(plans)
    return EXIT_OK if valid and not read_failed else EXIT_FAILED


def print_plan(plan: TestPlan) -> None:
    print(f"\nSuite:       {plan.suite.name} [{plan.suite.id}]" + (f" v{plan.suite.version}" if plan.suite.version else ""))
    print(f"Source:      {plan.source_path}")
    print(f"Application: {plan.application_url or '<missing>'}")
    for p in plan.preconditions:
        print(f"Precondition: {p}")
    if plan.test_data:
        print("Test data:")
        for key, entry in plan.test_data.items():
            print(f"  {key} = {entry.display()}  ({entry.source.value})")
    for case in plan.test_cases:
        tags = f"  tags: {', '.join(case.tags)}" if case.tags else ""
        print(f"\n  {case.id}: {case.name or '<no name>'}{tags}")
        for p in case.preconditions:
            print(f"    Precondition: {p}")
        for key, entry in case.test_data.items():
            print(f"    Data: {key} = {entry.display()}  ({entry.source.value})")
        for step in case.steps:
            action = f" [{step.action.value}]" if step.action else ""
            print(f"    {step.order}. {step.id}{action} {step.description}")
            if step.target:
                print(f"         target:   {step.target}")
            if step.value:
                print(f"         value:    {step.value}")
            if step.expected_result:
                print(f"         expected: {step.expected_result}")
        for r in case.expected_results:
            print(f"    Expected: {r}")


def cmd_inspect(args: argparse.Namespace) -> int:
    plans, read_failed = load_plans(args)
    for plan in plans:
        if args.format == "json":
            print(json.dumps(plan.model_dump(mode="json"), indent=2))
        elif args.format == "prompt":
            for case in plan.test_cases:
                task = build_agent_task(plan, case)
                print(f"\n===== {plan.plan_id} / {case.id} =====")
                print(task.prompt())
                if task.sensitive_data:
                    print(f"\n(sensitive values supplied separately: {', '.join(task.sensitive_data)})")
        else:
            print_plan(plan)
    return EXIT_FAILED if read_failed else EXIT_OK


def load_valid_plans(args: argparse.Namespace) -> list[TestPlan] | None:
    plans, read_failed = load_plans(args)
    if not validate_plans(plans) or read_failed:
        print("\nAborting: fix the errors above before running.", file=sys.stderr)
        return None
    return plans


def new_run_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]


def print_step_update(case: TestCaseResult, step: StepResult) -> None:
    from regression_engine.reporting.console import print_step_update as _print_step_update

    _print_step_update(case, step)


def print_generation(result: GenerationResult) -> None:
    label = f"  script [{result.status.value}]"
    if result.script_path:
        version = f" v{result.version}" if result.version else ""
        print(f"{label}{version} {result.script_path}")
        counts = ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in result.assertion_counts.items())
        print(f"            assertions: {counts}")
    else:
        print(f"{label} {result.reason}")
    for warning in result.warnings:
        print(f"            review: {warning}")


async def execute_cases(plans: list[TestPlan], settings, llm, run_id: str,
                        generate_scripts: bool = True) -> list[TestCaseResult]:
    from regression_engine.agent import AIBrowserAgent
    agent = AIBrowserAgent(settings, llm, run_id, on_step_update=print_step_update)
    agent.profile_dir = settings.runs_dir / run_id / "browser-profile"
    results = []
    for plan in plans:
        for case in plan.test_cases:
            print(f"\n=== {plan.plan_id} / {case.id}: {case.name} ===", flush=True)
            result = None
            for attempt in range(1, settings.ai_max_attempts + 1):
                agent.run_id = run_id if attempt == 1 else f"{run_id}-r{attempt}"
                if attempt > 1:
                    print(f"  AI execution attempt {attempt}/{settings.ai_max_attempts}", flush=True)
                result = await agent.execute(plan, case)
                if result.status == Status.PASSED:
                    break
            assert result is not None
            results.append(result)
            from regression_engine.reporting.console import print_ai_result

            print_ai_result(result)
            from regression_engine.utils import format_duration

            print(f"  => {result.status.value.upper()} in {format_duration(result.duration_ms)}  ({result.artifacts_dir})")
            if result.locators_file:
                print(f"  locators: {result.locators_file}")
            if generate_scripts:
                from regression_engine.codegen.generate import generate_script

                generation = await generate_script(settings, plan, case, Path(result.artifacts_dir), result)
                result.generated_script_path = generation.script_path
                print_generation(generation)
    return results


def cmd_execute(args: argparse.Namespace) -> int:
    from regression_engine.agent import LLMConfigurationError, create_llm, describe_llm

    plans = load_valid_plans(args)
    if plans is None:
        return EXIT_FAILED
    settings = get_settings()
    if args.headed:
        settings.headless = False
    try:
        llm = create_llm(settings)
    except LLMConfigurationError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return EXIT_FAILED
    settings.ensure_output_dirs()
    run_id = new_run_id()
    print(f"\nRun {run_id}  LLM {describe_llm(settings)}  browser {'headless' if settings.headless else 'headed'}")
    from regression_engine.utils import format_duration

    started = time.monotonic()
    try:
        results = asyncio.run(execute_cases(plans, settings, llm, run_id, generate_scripts=not args.no_scripts))
    except KeyboardInterrupt:
        print(f"\nRun interrupted after {format_duration((time.monotonic() - started) * 1000)}")
        return EXIT_FAILED

    counts: dict[str, int] = {}
    for result in results:
        counts[result.status.value] = counts.get(result.status.value, 0) + 1
    print(f"\nSummary: {len(results)} test case(s): " + ", ".join(f"{n} {s}" for s, n in sorted(counts.items())))
    print(f"Total time: {format_duration((time.monotonic() - started) * 1000)}")
    print(f"Records: {settings.runs_dir / run_id}")
    if not args.no_scripts:
        scripts = sum(1 for r in results if r.generated_script_path)
        print(f"Scripts: {scripts} of {len(results)} test case(s) in {settings.scripts_dir}")
    return EXIT_OK if all(r.status == Status.PASSED for r in results) else EXIT_FAILED


def cmd_generate(args: argparse.Namespace) -> int:
    from regression_engine.codegen import PlaywrightScriptGenerator, find_case_dir
    from regression_engine.codegen.model_generator import ModelScriptGenerator

    plans = load_valid_plans(args)
    if plans is None:
        return EXIT_FAILED
    settings = get_settings()
    settings.ensure_output_dirs()
    generator = PlaywrightScriptGenerator(settings)
    model_generator = None
    if args.model:
        from regression_engine.agent import LLMConfigurationError, create_script_llm, describe_script_llm
        try:
            llm = create_script_llm(settings)
            llm_name = describe_script_llm(settings)
        except LLMConfigurationError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return EXIT_FAILED
        print(f"Model script generation with {llm_name}")
        model_generator = ModelScriptGenerator(settings, llm, llm_name=llm_name)
    results: list[GenerationResult] = []
    for plan in plans:
        for case in plan.test_cases:
            print(f"\n=== {plan.plan_id} / {case.id}: {case.name} ===")
            case_dir = find_case_dir(settings.runs_dir, plan.plan_id, case.id, args.run_id)
            if case_dir is None:
                where = f"run {args.run_id}" if args.run_id else str(settings.runs_dir)
                result = GenerationResult(plan_id=plan.plan_id, test_case_id=case.id, status=GenerationStatus.SKIPPED,
                                          reason=f"no AI execution of this test case found in {where}")
            else:
                print(f"  execution: {case_dir}")
                if model_generator:
                    result = asyncio.run(model_generator.generate(plan, case, case_dir))
                else:
                    result = generator.generate(plan, case, case_dir)
            print_generation(result)
            results.append(result)
    counts: dict[str, int] = {}
    for result in results:
        counts[result.status.value] = counts.get(result.status.value, 0) + 1
    print(f"\nSummary: {len(results)} test case(s): " + ", ".join(f"{n} {s}" for s, n in sorted(counts.items())))
    ok = {GenerationStatus.GENERATED, GenerationStatus.UNCHANGED}
    return EXIT_OK if results and all(r.status in ok for r in results) else EXIT_FAILED


def cmd_run(args: argparse.Namespace) -> int:
    """The complete workflow for every selected test case, in one command."""
    from regression_engine.agent import LLMConfigurationError, create_llm, describe_llm
    from regression_engine.config import BrowserType
    from regression_engine.pipeline import RegressionPipeline
    from regression_engine.reporting import Reporter

    settings = get_settings()
    if args.headed:
        settings.headless = False
    if args.browser:
        settings.browser = BrowserType(args.browser)
    try:
        llm = create_llm(settings)
    except LLMConfigurationError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return EXIT_FAILED
    run_id = new_run_id()
    recover = settings.auto_recovery and not args.no_recover and not args.ai_only
    plan = args.plan_option or args.plan
    mode = "AI-only" if args.ai_only else f"recovery {'on' if recover else 'off'}"
    from regression_engine.agent.llm_provider import describe_script_llm
    from regression_engine.codegen.generate import uses_script_model

    script_model = describe_script_llm(settings) if uses_script_model(settings) else "rules"
    print(f"Regression run {run_id}  LLM {describe_llm(settings)}  scripts {script_model}  browser {settings.browser.value} "
          f"{'headless' if settings.headless else 'headed'}  {mode}")
    reporter = Reporter(settings)
    pipeline = RegressionPipeline(
        settings, llm, run_id, app_url=args.app_url, recover=recover, ai_only=args.ai_only,
        llm_name=describe_llm(settings),
        options={"plan": str(plan) if plan else None, "case_ids": args.case_ids, "tags": args.tags,
                 "app_url": args.app_url, "recover": recover, "ai_only": args.ai_only},
        on_progress=lambda text: print(text, flush=True), on_step_update=print_step_update,
        on_recovery_done=reporter.print_recovery,
    )
    from regression_engine.utils import format_duration

    started = time.monotonic()
    try:
        report = asyncio.run(pipeline.run(plan, args.case_ids, args.tags))
    except KeyboardInterrupt:
        print(f"\nRun interrupted after {format_duration((time.monotonic() - started) * 1000)}")
        return EXIT_FAILED
    path = pipeline.write_report()
    reporter.print_regression(report, path)
    print(f"Total time: {format_duration(report.duration_ms or (time.monotonic() - started) * 1000)}")
    cases = [c for p in report.plans for c in p.cases]
    ok = (bool(cases) and all(c.status.value in ("PASSED", "RECOVERED") for c in cases)
          and not any(p.error for p in report.plans))
    return EXIT_OK if ok else EXIT_FAILED


def cmd_excel(args: argparse.Namespace) -> int:
    from regression_engine.models import RegressionReport
    from regression_engine.reporting.excel import write_excel

    settings = get_settings()
    source = args.source
    if source is None:
        candidates = [*settings.reports_dir.glob("regression_*.json"), *settings.pipeline_dir.glob("*/status.json")]
        source = max(candidates, key=lambda p: p.stat().st_mtime, default=None)
        if source is None:
            print(f"[ERROR] No regression run found in {settings.output_dir}; run: python main.py --plan PLAN",
                  file=sys.stderr)
            return EXIT_FAILED
    text = source.read_text(encoding="utf-8")
    if json.loads(text).get("report_type") == "playwright_execution":
        from regression_engine.models import ScriptRunReport

        script_report = ScriptRunReport.model_validate_json(text)
        path = save_script_excel(script_report.run_id, [script_report],
                                 settings.reports_dir / f"playwright_{safe_name(script_report.run_id)}.xlsx")
        print(f"Excel: {path.resolve()}")
        return EXIT_OK
    report = RegressionReport.model_validate_json(text)
    path = settings.reports_dir / f"regression_{safe_name(report.run_id)}.xlsx"
    try:
        write_excel(report, path)
    except PermissionError:
        path = path.with_name(f"{path.stem}_{datetime.now():%H%M%S}.xlsx")
        write_excel(report, path)
    s = report.summary
    state = "finished" if report.finished else "IN PROGRESS"
    print(f"Run {report.run_id} ({state}): {s.total} test case(s): {s.passed + s.recovered} PASS, {s.failed} FAIL, "
          f"{s.blocked} BLOCKED, {s.error} ERROR, {s.needs_review} NEEDS_REVIEW")
    print(f"Excel: {path.resolve()}")
    return EXIT_OK


def cmd_history(args: argparse.Namespace) -> int:
    from regression_engine.history import ExecutionHistory

    settings = get_settings()
    history = ExecutionHistory(settings.history_dir)
    plans = None
    if args.plan or args.case_ids or args.tags:
        plans, _ = load_plans(args)
    keys = ([(p.plan_id, c.id) for p in plans for c in p.test_cases] if plans is not None
            else list(dict.fromkeys((e.plan_id, e.test_case_id) for e in history.entries())))
    if not keys:
        print(f"No execution history in {history.path}")
        return EXIT_OK
    for plan_id, case_id in keys:
        entries = history.entries(plan_id, case_id)[-args.limit:]
        print(f"\n{plan_id} / {case_id}: {len(entries)} run(s) shown")
        for e in reversed(entries):
            version = f" v{e.script_version}" if e.script_version else ""
            print(f"  {e.recorded_at:%Y-%m-%d %H:%M:%S}  {e.run_id}  [{e.status.value:<12}]{version}  {e.reason or ''}")
    return EXIT_OK


def cmd_run_scripts(args: argparse.Namespace) -> int:
    from regression_engine.config import BrowserType
    from regression_engine.execution import ScriptRunner
    from regression_engine.reporting import Reporter

    plans = load_valid_plans(args)
    if plans is None:
        return EXIT_FAILED
    settings = get_settings()
    if args.headed:
        settings.headless = False
    if args.browser:
        settings.browser = BrowserType(args.browser)
    settings.ensure_output_dirs()
    run_id = new_run_id()
    reporter = Reporter(settings)
    print(f"\nRun {run_id}  Playwright scripts via pytest  browser {settings.browser.value} "
          f"{'headless' if settings.headless else 'headed'}")
    runner = ScriptRunner(settings, run_id, app_url=args.app_url, on_case_done=reporter.print_case)
    recover = args.recover and not args.no_recover
    excel = settings.reports_dir / f"playwright_{safe_name(run_id)}.xlsx"
    reports = []
    ok = True
    for plan in plans:
        report = runner.run_plan(plan)
        path = reporter.write_json(report)
        reporter.print_summary(report, path)
        reports.append(report)
        excel = save_script_excel(run_id, reports, excel)
        recovered = set()
        if recover:
            recovery = run_recovery(settings, plan, report.results, path, args.app_url)
            recovered = {r.test_case_id for r in recovery.results if r.final_status.value == "RECOVERED"} if recovery else set()
        passed = all(r.status == ScriptRunStatus.PASSED or r.test_case_id in recovered for r in report.results)
        ok = ok and report.summary.total > 0 and passed
    print(f"Artifacts: {settings.script_runs_dir / run_id}")
    print(f"Excel:     {excel.resolve()}")
    return EXIT_OK if ok else EXIT_FAILED


def save_script_excel(run_id: str, reports: list, path: Path) -> Path:
    """Write the script run's Excel sheet; if the file is open in Excel, save it under another name."""
    from regression_engine.reporting.excel import write_script_excel

    try:
        return write_script_excel(run_id, reports, path)
    except PermissionError:
        other = path.with_name(f"{path.stem.split('__')[0]}__{datetime.now():%H%M%S}.xlsx")
        print(f"  ({path.name} is open in another program; saved as {other.name})")
        return write_script_excel(run_id, reports, other)


def run_recovery(settings, plan: TestPlan, results: list[ScriptCaseResult], source_report: Path | None,
                 app_url: str | None) -> RecoveryReport | None:
    """Analyse and self-heal the failed (FAILED/ERROR) scripts with the configured AI model and browser agent."""
    from regression_engine.agent import LLMConfigurationError, create_llm, describe_llm
    from regression_engine.recovery import RecoveryEngine
    from regression_engine.reporting import Reporter

    failures = [r for r in results if r.status in (ScriptRunStatus.FAILED, ScriptRunStatus.ERROR)]
    if not failures:
        return None
    try:
        llm = create_llm(settings)
    except LLMConfigurationError as exc:
        print(f"\nRecovery skipped (failures stay as reported): {exc}", file=sys.stderr)
        return None
    recovery_id = "rec-" + new_run_id()
    print(f"\nRecovery {recovery_id}: {len(failures)} failed test case(s), LLM {describe_llm(settings)}")
    engine = RecoveryEngine(settings, llm, recovery_id, app_url=app_url,
                            on_progress=lambda text: print(f"  [recovery] {text}", flush=True))
    report = asyncio.run(engine.recover_plan(plan, failures, str(source_report) if source_report else None))
    reporter = Reporter(settings)
    for result in report.results:
        reporter.print_recovery(result)
    reporter.print_recovery_summary(report, reporter.write_json(report))
    return report


def cmd_recover(args: argparse.Namespace) -> int:
    plans = load_valid_plans(args)
    if plans is None:
        return EXIT_FAILED
    settings = get_settings()
    if args.headed:
        settings.headless = False
    settings.ensure_output_dirs()
    ok = True
    for plan in plans:
        path = args.report or max(settings.reports_dir.glob(f"playwright_*_{safe_name(plan.plan_id)}.json"),
                                  key=lambda p: p.stat().st_mtime, default=None)
        if path is None or not path.is_file():
            print(f"[{plan.plan_id}] no Playwright execution report found; run: python main.py run-scripts")
            ok = False
            continue
        report = ScriptRunReport.model_validate_json(path.read_text(encoding="utf-8"))
        if report.plan_id != plan.plan_id:
            continue
        selected = {c.id for c in plan.test_cases}
        results = [r for r in report.results if r.test_case_id in selected]
        print(f"\n[{plan.plan_id}] report {path}")
        if not any(r.status in (ScriptRunStatus.FAILED, ScriptRunStatus.ERROR) for r in results):
            print("  nothing to recover: no FAILED or ERROR test case")
            continue
        recovery = run_recovery(settings, plan, results, path, args.app_url)
        ok = ok and recovery is not None and recovery.summary.recovered == recovery.summary.total
    return EXIT_OK if ok else EXIT_FAILED


def cmd_approve(args: argparse.Namespace) -> int:
    import getpass

    from regression_engine.codegen.registry import ScriptRegistry
    from regression_engine.models import ScriptApproval
    from regression_engine.test_plan import case_fingerprint
    from regression_engine.utils import text_sha256, utc_now

    if not (args.case_ids or args.tags or args.all):
        print("[ERROR] Choose the test cases to approve with --case or --tag, or pass --all.", file=sys.stderr)
        return EXIT_FAILED
    plans = load_valid_plans(args)
    if plans is None:
        return EXIT_FAILED
    settings = get_settings()
    registry = ScriptRegistry(settings.scripts_dir)
    approver = args.by or getpass.getuser()
    ok = True
    for plan in plans:
        for case in plan.test_cases:
            manifest = registry.existing(plan.plan_id, case.id)
            label = f"{plan.plan_id} / {case.id}"
            if manifest is None:
                print(f"  [skipped ] {label}: no generated script")
                ok = False
                continue
            version = manifest.latest
            path = registry.script_path(manifest, version)
            problem = None
            if not path.is_file():
                problem = f"{path} is missing"
            elif version.file_sha256 and text_sha256(path.read_text(encoding="utf-8")) != version.file_sha256:
                problem = f"{path.name} was modified after it was generated; restore or regenerate it"
            elif version.plan_fingerprint and version.plan_fingerprint != case_fingerprint(plan, case):
                problem = "the test case changed in the plan since the script was generated; regenerate it"
            if problem:
                print(f"  [refused ] {label} v{version.version}: {problem}")
                ok = False
            elif version.approval:
                print(f"  [approved] {label} v{version.version}: already approved by {version.approval.approved_by}")
            else:
                registry.approve(manifest, version, ScriptApproval(approved_by=approver, approved_at=utc_now(), note=args.note))
                print(f"  [approved] {label} v{version.version} by {approver}: {path}")
                for warning in version.warnings:
                    print(f"             reviewed: {warning}")
    return EXIT_OK if ok else EXIT_FAILED


def cmd_config(_: argparse.Namespace) -> int:
    for key, value in get_settings().model_dump(mode="json").items():
        if value and ("key" in key or "secret" in key):
            value = "****"
        print(f"{key} = {value}")
    return EXIT_OK


COMMANDS = {
    "validate": cmd_validate,
    "inspect": cmd_inspect,
    "execute": cmd_execute,
    "generate": cmd_generate,
    "run-scripts": cmd_run_scripts,
    "rerun": cmd_run_scripts,
    "approve": cmd_approve,
    "recover": cmd_recover,
    "run": cmd_run,
    "history": cmd_history,
    "excel": cmd_excel,
    "config": cmd_config,
}


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] not in COMMANDS and argv[0] not in ("-h", "--help", "--version"):
        argv.insert(0, "run")  # python main.py --plan FILE  ==  python main.py run --plan FILE
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=get_settings().log_level.upper(),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )
    try:
        return COMMANDS[args.command](args)
    except (TestPlanReadError, TestCaseSelectionError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return EXIT_FAILED
    except NotImplementedError:
        print(f"'{args.command}' is not implemented yet.", file=sys.stderr)
        return EXIT_NOT_IMPLEMENTED


if __name__ == "__main__":
    sys.exit(main())
