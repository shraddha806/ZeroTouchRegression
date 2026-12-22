"""Excel result sheets.

`write_excel`: a complete regression run (`regression_<run_id>.xlsx`), from
the same `RegressionReport` as the JSON report, so it can be produced during
a run (from status.json) or afterwards.

`write_script_excel`: a run of the Playwright scripts alone, no AI
(`playwright_<run_id>.xlsx`), from the `ScriptRunReport` of each plan.

    Summary   one row per test case: PASS / FAIL (or BLOCKED, ERROR, NEEDS_REVIEW), reason, duration
    Results   one row per expected result: expected, actual, PASS / FAIL / NOT VERIFIED, step duration
    Run       run id, dates, model, plan files, totals
"""

import ast
import re
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from pydantic import ValidationError

from regression_engine.models import (
    CaseStatus,
    ExpectedResultCoverage,
    RegressionReport,
    ScriptCaseResult,
    ScriptManifest,
    ScriptRunReport,
    ScriptRunStatus,
    ScriptStepStatus,
)

MAX_CELL = 32000  # Excel's limit is 32,767 characters per cell
CASE_RESULT = {
    CaseStatus.PASSED: "PASS",
    CaseStatus.RECOVERED: "PASS",
    CaseStatus.FAILED: "FAIL",
}
FILLS = {
    "PASS": "C6EFCE",
    "FAIL": "FFC7CE",
    "NOT VERIFIED": "FFEB9C",
    "NOT AUTOMATED": "FFEB9C",
    "NOT RUN": "D9D9D9",
    "NEEDS_REVIEW": "FFEB9C",
    "BLOCKED": "D9D9D9",
    "ERROR": "F4B183",
    "RUNNING": "DDEBF7",
    "PENDING": "DDEBF7",
}
HEADER_FILL = PatternFill("solid", fgColor="305496")
HEADER_FONT = Font(bold=True, color="FFFFFF")
WRAP = Alignment(wrap_text=True, vertical="top")


def case_result(status: CaseStatus) -> str:
    return CASE_RESULT.get(status, status.value)


def write_excel(report: RegressionReport, path: Path) -> Path:
    workbook = Workbook()
    summary = workbook.active
    summary.title = "Summary"
    _table(summary, ["Plan", "Test Case ID", "Test Case", "Result", "Status", "Reason", "Duration (s)",
                     "Previous Status", "Expected Results Met"], [
        [case.plan_id, case.test_case_id, case.test_case_name, case_result(case.status), case.status.value,
         case.reason, _seconds(case.duration_ms), case.previous_status.value if case.previous_status else "",
         _met_count(case)]
        for plan in report.plans for case in plan.cases
    ], widths=[22, 14, 40, 10, 14, 70, 12, 15, 14], result_columns=(4,))

    results = workbook.create_sheet("Results")
    rows = []
    for plan in report.plans:
        for case in plan.cases:
            for outcome in case.expected_results:
                result = {True: "PASS", False: "FAIL", None: "NOT VERIFIED"}[outcome.met]
                rows.append([case.test_case_id, case.test_case_name,
                             "Test case" if outcome.step_id == "EXPECTED" else outcome.step_id,
                             outcome.expected, (outcome.actual or "")[:MAX_CELL], result,
                             _seconds(outcome.duration_ms), case_result(case.status)])
            if not case.expected_results:
                rows.append([case.test_case_id, case.test_case_name, "", "", case.reason or "",
                             case_result(case.status), "", case_result(case.status)])
    _table(results, ["Test Case ID", "Test Case", "Step", "Expected Result", "Actual Result", "Result",
                     "Step Duration (s)", "Test Case Result"], rows,
           widths=[14, 32, 10, 55, 90, 13, 12, 14], result_columns=(6, 8))

    run = workbook.create_sheet("Run")
    s = report.summary
    executed = s.passed + s.recovered + s.failed
    info = [
        ("Run ID", report.run_id),
        ("Started", report.started_at.astimezone().strftime("%Y-%m-%d %H:%M:%S")),
        ("Finished", report.finished_at.astimezone().strftime("%Y-%m-%d %H:%M:%S") if report.finished_at else "in progress"),
        ("Duration (s)", _seconds(report.duration_ms) if report.finished else ""),
        ("Model", report.llm or ""),
        ("Plans", ", ".join(p.source for p in report.plans)),
        ("Test cases", s.total),
        ("Passed", s.passed + s.recovered),
        ("Failed", s.failed),
        ("Blocked", s.blocked),
        ("Error", s.error),
        ("Needs review", s.needs_review),
        ("Pass rate (of executed)", f"{(s.passed + s.recovered) / executed:.0%}" if executed else ""),
        ("JSON report", str(Path(report.status_file or "").parent) if report.status_file else ""),
    ]
    for row in info:
        run.append(row)
        run.cell(run.max_row, 1).font = Font(bold=True)
    run.column_dimensions["A"].width, run.column_dimensions["B"].width = 26, 90

    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    return path


SCRIPT_RESULT = {ScriptRunStatus.PASSED: "PASS", ScriptRunStatus.FAILED: "FAIL"}
NOT_AUTOMATED = "The generated script has no assertion for this expected result; check it by hand."


def write_script_excel(run_id: str, reports: list[ScriptRunReport], path: Path) -> Path:
    workbook = Workbook()
    summary = workbook.active
    summary.title = "Summary"
    cases = [(report, case) for report in reports for case in report.results]
    rows = []
    for report, case in cases:
        rows.append([report.plan_id, case.test_case_id, case.test_case_name,
                     SCRIPT_RESULT.get(case.status, case.status.value), case.reason or "",
                     f"v{case.script_version}" if case.script_version else "", _seconds(case.duration_ms),
                     _script_met_count(case)])
    _table(summary, ["Plan", "Test Case ID", "Test Case", "Result", "Reason", "Script", "Duration (s)",
                     "Expected Results Passed"], rows, widths=[22, 14, 40, 10, 70, 8, 12, 16], result_columns=(4,))

    results = workbook.create_sheet("Results")
    rows = []
    for _, case in cases:
        case_result_text = SCRIPT_RESULT.get(case.status, case.status.value)
        outcomes = script_outcomes(case)
        for step_id, expected, actual, result, duration in outcomes:
            rows.append([case.test_case_id, case.test_case_name, step_id, expected, actual[:MAX_CELL], result,
                         _seconds(duration), case_result_text])
        if not outcomes:
            rows.append([case.test_case_id, case.test_case_name, "", "", case.reason or "", case_result_text, "",
                         case_result_text])
    _table(results, ["Test Case ID", "Test Case", "Step", "Expected Result", "Actual Result", "Result",
                     "Step Duration (s)", "Test Case Result"], rows,
           widths=[14, 32, 10, 55, 90, 15, 12, 14], result_columns=(6, 8))

    run = workbook.create_sheet("Run")
    statuses = [c.status for _, c in cases]
    passed, failed = statuses.count(ScriptRunStatus.PASSED), statuses.count(ScriptRunStatus.FAILED)
    executed = passed + failed + statuses.count(ScriptRunStatus.ERROR)
    started = min((r.started_at for r in reports), default=None)
    finished = max((r.finished_at for r in reports if r.finished_at), default=None)
    info = [
        ("Run ID", run_id),
        ("Mode", "Playwright scripts only (no AI)"),
        ("Started", started.astimezone().strftime("%Y-%m-%d %H:%M:%S") if started else ""),
        ("Finished", finished.astimezone().strftime("%Y-%m-%d %H:%M:%S") if finished else "in progress"),
        ("Plans", ", ".join(r.plan_source or r.plan_id for r in reports)),
        ("Test cases", len(cases)),
        ("Passed", passed),
        ("Failed", failed),
        ("Blocked", statuses.count(ScriptRunStatus.BLOCKED)),
        ("Error", statuses.count(ScriptRunStatus.ERROR)),
        ("Pass rate (of executed)", f"{passed / executed:.0%}" if executed else ""),
    ]
    for row in info:
        run.append(row)
        run.cell(run.max_row, 1).font = Font(bold=True)
    run.column_dimensions["A"].width, run.column_dimensions["B"].width = 26, 90

    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    return path


def script_outcomes(case: ScriptCaseResult) -> list[tuple[str, str, str, str, int]]:
    """(step, expected, actual, result, duration ms) per expected result of a script run."""
    coverage = _coverage(case)
    outcomes = []
    for step in case.steps:
        for expected in step.expected_results:
            checks = coverage.get((step.step_id, expected))
            failure = next((f for f in case.assertion_failures if f.step_id == step.step_id and f.message == expected), None)
            if step.status == ScriptStepStatus.NOT_RUN:
                result, actual = "NOT RUN", "Not run: an earlier step did not pass"
            elif failure or (step.status == ScriptStepStatus.FAILED and checks is None):
                result, actual = "FAIL", _failure_text(step.error or step.actual_result)
            elif step.status == ScriptStepStatus.ERROR:
                result, actual = "ERROR", step.actual_result
            elif step.status == ScriptStepStatus.FAILED:
                result, actual = "NOT VERIFIED", "Not checked: another expected result of this step failed first"
            elif checks is not None and not checks:
                result, actual = "NOT AUTOMATED", NOT_AUTOMATED
            else:
                result, actual = "PASS", _passed_text(checks)
            outcomes.append(("Test case" if step.step_id == "EXPECTED" else step.step_id, expected, actual, result,
                             step.duration_ms))
    return outcomes


def _coverage(case: ScriptCaseResult) -> dict[tuple[str, str], list[str]]:
    """The assertions the script version has for each (step, expected result); missing when unknown."""
    if not case.script or not case.script_version:
        return {}
    try:
        manifest = ScriptManifest.model_validate_json((Path(case.script).parent / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValidationError, ValueError):
        return {}
    version = next((v for v in manifest.versions if v.version == case.script_version), None)
    items: list[ExpectedResultCoverage] = version.expected_results if version else []
    return {(c.step_id or "EXPECTED", c.expected): c.assertions for c in items}


CHECK = re.compile(r"\.(to_contain_text|to_have_text|to_have_value|to_have_title|to_have_url)\((re\.compile\()?('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")")
STATE = re.compile(r"\.(not_to_be_checked|to_be_checked|to_be_visible|to_be_hidden|to_be_enabled|to_be_disabled|to_be_empty|not_to_be_empty)\(")
NAME = re.compile(r"name=('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")")


def _passed_text(checks: list[str] | None) -> str:
    if not checks:
        return "Passed"
    found = []
    for code in checks:
        check, state, name = CHECK.search(code), STATE.search(code), NAME.search(code)
        if check:
            kind, is_pattern, literal = check.groups()
            text = _literal(literal)
            what = {"to_have_title": "page title", "to_have_url": "page address", "to_have_value": "field value"}.get(kind, "page")
            found.append(f"{what} matches the expected pattern" if is_pattern and kind == "to_contain_text"
                         else f"{what} matches {text!r}" if is_pattern else f"{what} shows {text!r}")
        elif state:
            subject = _literal(name.group(1)) if name else "the element"
            found.append(f"{subject!r} {state.group(1).replace('_', ' ').replace('to be ', 'is ')}")
    return "Passed: " + "; ".join(dict.fromkeys(found)) if found else "Passed"


def _literal(text: str) -> str:
    try:
        return str(ast.literal_eval(text))
    except (ValueError, SyntaxError):
        return text.strip("'\"")


def _failure_text(error: str | None) -> str:
    """Playwright's failure explanation, without the call log noise."""
    text = (error or "").strip()
    cut = text.find("Call log:")
    return (text[:cut] if cut > 0 else text).strip() or "Failed"


def _script_met_count(case: ScriptCaseResult) -> str:
    outcomes = script_outcomes(case)
    if not outcomes:
        return ""
    return f"{sum(1 for o in outcomes if o[3] == 'PASS')} / {len(outcomes)}"


def _table(sheet, headers: list[str], rows: list[list], widths: list[int], result_columns: tuple[int, ...]) -> None:
    sheet.append(headers)
    for cell in sheet[1]:
        cell.fill, cell.font, cell.alignment = HEADER_FILL, HEADER_FONT, Alignment(vertical="center")
    for row in rows:
        sheet.append(row)
        for cell in sheet[sheet.max_row]:
            cell.alignment = WRAP
        for column in result_columns:
            cell = sheet.cell(sheet.max_row, column)
            colour = FILLS.get(str(cell.value))
            if colour:
                cell.fill = PatternFill("solid", fgColor=colour)
                cell.font = Font(bold=True)
    for index, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions


def _seconds(ms: int | None) -> float | str:
    return round(ms / 1000, 1) if ms else ""


def _met_count(case) -> str:
    if not case.expected_results:
        return ""
    met = sum(1 for o in case.expected_results if o.met is True)
    return f"{met} / {len(case.expected_results)}"
