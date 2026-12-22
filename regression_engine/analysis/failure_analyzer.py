"""Failure analysis of a failed generated Playwright script.

Collects the evidence of a failed script execution:

- the failed test case and step, and the step's expected results as
  written in the original test plan (never taken from the script);
- the error message and the failed assertion (Playwright's expected and
  received values, call log);
- the failure screenshot and the page state at the failure (URL, title,
  ARIA snapshot, interactive elements) recorded by the script;
- the script's code for the step and the locators it uses;
- what the AI agent observed when the same step passed originally;

adds deterministic signals (cheap rules on the error and page state) and
sends it to the same AI model the browser agent uses, which classifies the
cause: locator change, timing, browser state, application defect, test
data, environment or unknown. The classification is a hypothesis: the
recovery engine confirms it by having the AI browser agent re-execute the
test case, and never changes a script because of the analysis alone.
"""

import asyncio
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from regression_engine.dom.sanitize import sanitize_aria_snapshot, sanitize_data, strip_field_values
from regression_engine.execution.catalog import script_step_functions
from regression_engine.models import (
    AUTOMATION_ISSUES,
    AssertionFailure,
    FailureAnalysis,
    LocatorMap,
    ScriptCaseResult,
    ScriptStepStatus,
    TestCase,
    TestPlan,
)
from regression_engine.redaction import Redactor

MAX_ARIA_CHARS = 8000
MAX_ELEMENTS_CHARS = 6000
MAX_ERROR_CHARS = 3000
NAME_ARGUMENT = re.compile(r"""name=(["'])(.+?)\1""")

ANALYST_RULES = """\
You analyse why an automated Playwright regression script failed. The script was generated from an earlier \
execution of the same approved test case in which every step passed. Decide, from the evidence only, what caused \
the failure.

Rules:
- The expected results come from the approved test plan and are fixed. Never propose changing, weakening or \
removing an expected result or an assertion, and never treat a failed assertion as acceptable.
- Do not assume the failure is an automation problem. If the page shows that the application behaved differently \
from the expected result (an error or validation message, wrong data, a missing or broken feature, the wrong page), \
classify it as application_defect, even if the script could be made to pass.
- Classifications:
  locator_change: the intended element is present but its role, accessible name, label, text, test id or structure \
changed, so the script's locator no longer matches it;
  timing: the expected state appeared later than the script waited, or the script acted before the page was ready;
  browser_state: an unexpected dialog, popup, tab, overlay, focus problem or leftover page/session state;
  application_defect: the application does not meet the expected result;
  test_data: the test data is wrong, missing or rejected (for example an unknown account);
  environment: the application, network or browser was unavailable or misconfigured;
  unknown: the evidence is not sufficient.
- automation_issue is true only for locator_change, timing and browser_state.
- suggested_correction: for automation issues, the concrete script change (the locator to use, what to wait for, \
how to handle the dialog); null otherwise.
- evidence: quote the concrete facts (error text, page text, element names) your classification rests on.
"""


class AnalysisError(Exception):
    pass


@dataclass
class FailureEvidence:
    plan_id: str
    test_case_id: str
    test_case_name: str
    run_id: str
    status: str
    reason: str | None
    step_id: str | None
    step_description: str | None
    step_action: str | None
    step_target: str | None
    step_value: str | None
    expected_results: list[str]
    case_expected_results: list[str]
    error: str | None
    assertion: dict | None
    screenshot: str | None
    page: dict[str, Any]
    script: str | None
    script_version: int | None
    script_code: str | None
    script_locators: list[str]
    ai_actual_result: str | None
    browser_log: list[str]
    steps: list[str]
    signals: list[str] = field(default_factory=list)

    def to_json(self) -> dict:
        return asdict(self)


def failed_step(result: ScriptCaseResult):
    return next((s for s in result.steps if s.status in (ScriptStepStatus.FAILED, ScriptStepStatus.ERROR)), None)


def plan_expected_results(case: TestCase, step_id: str | None) -> list[str]:
    """A step's expected results exactly as the plan states them."""
    if step_id == "EXPECTED":
        return list(case.expected_results)
    step = next((s for s in case.steps if s.id == step_id), None)
    return [step.expected_result] if step and step.expected_result else []


def load_locator_map(path: Path | None) -> LocatorMap | None:
    try:
        return LocatorMap.model_validate_json(path.read_text(encoding="utf-8")) if path else None
    except (OSError, ValueError):
        return None


def step_locators(locators: LocatorMap | None, step_id: str | None) -> list[str]:
    """The recommended locators of the elements a step interacted with, in order."""
    if locators is None or step_id is None:
        return []
    record = next((s for s in locators.steps if s.step_id == step_id), None)
    found = []
    for interaction in record.interactions if record else []:
        element = locators.elements.get(interaction.element_ref or "")
        if element and element.recommended and element.recommended.playwright_python not in found:
            found.append(element.recommended.playwright_python)
    return found


def collect_evidence(plan: TestPlan, case: TestCase, failure: ScriptCaseResult, redactor: Redactor) -> FailureEvidence:
    step = failed_step(failure)
    step_id = step.step_id if step else None
    plan_step = next((s for s in case.steps if s.id == step_id), None)
    page = _read_json(Path(step.dom_snapshot)) if step and step.dom_snapshot else {}
    page = {
        "url": page.get("url"),
        "title": page.get("title"),
        "aria_snapshot": sanitize_aria_snapshot(page.get("aria_snapshot"), redactor),
        "elements": sanitize_data(page.get("elements") or [], redactor),
        "capture_error": page.get("error"),
    } if page else {}

    script_code = None
    if failure.script and step_id and Path(failure.script).is_file():
        script_code = script_step_functions(Path(failure.script).read_text(encoding="utf-8")).get(step_id)
    source = Path(failure.reproduction.source_execution) if failure.reproduction.source_execution else None
    locators = step_locators(load_locator_map(source.parent / "locators.json" if source else None), step_id)

    error = redactor.text(strip_field_values(step.error)) if step and step.error else None
    assertion = next((a for a in failure.assertion_failures if a.step_id == step_id), None)
    evidence = FailureEvidence(
        plan_id=plan.plan_id,
        test_case_id=case.id,
        test_case_name=case.name or case.id,
        run_id=failure.run_id,
        status=failure.status.value,
        reason=redactor.text(failure.reason),
        step_id=step_id,
        step_description=plan_step.description if plan_step else (step.description if step else None),
        step_action=plan_step.action.value if plan_step and plan_step.action else None,
        step_target=plan_step.target if plan_step else None,
        step_value=plan_step.value if plan_step else None,
        expected_results=plan_expected_results(case, step_id),
        case_expected_results=list(case.expected_results),
        error=error[:MAX_ERROR_CHARS] if error else None,
        assertion=_assertion(assertion, redactor),
        screenshot=step.screenshot if step else None,
        page=page,
        script=failure.script,
        script_version=failure.script_version,
        script_code=script_code,
        script_locators=locators,
        ai_actual_result=redactor.text(step.ai_actual_result) if step else None,
        browser_log=[redactor.text(line) for line in (step.browser_log if step else [])][-20:],
        steps=[f"{s.step_id} {s.status.value}" for s in failure.steps],
    )
    evidence.signals = rule_signals(evidence)
    return evidence


def rule_signals(e: FailureEvidence) -> list[str]:
    """Deterministic hints for the analysis; they are not a classification on their own."""
    signals = []
    error = e.error or e.reason or ""
    aria = e.page.get("aria_snapshot") or ""
    if "Timeout" in error and re.search(r"waiting for (get_by_|locator\()", error):
        signals.append("an action timed out waiting for an element: the locator matched nothing or the element "
                       "never became actionable")
    if "strict mode violation" in error:
        signals.append("the locator matched more than one element")
    if "element(s) not found" in error:
        signals.append("an assertion's target element was not found on the page")
    if error.startswith("AssertionError"):
        signals.append("an assertion failed: an expected result was not observed within the timeout")
    if re.search(r"net::ERR_|ERR_CONNECTION|ECONNREFUSED", error):
        signals.append("a navigation failed: the application could not be reached")
    if "Expected a JavaScript dialog" in error:
        signals.append("the JavaScript dialog the script expects did not appear")
    if "has been closed" in error:
        signals.append("the page, context or browser was closed unexpectedly")
    for name in dict.fromkeys(m.group(2) for loc in e.script_locators for m in NAME_ARGUMENT.finditer(loc)):
        if aria and name not in aria:
            signals.append(f"the element named {name!r} that the script targets is not in the page's accessibility tree")
    for line in aria.splitlines():
        match = re.match(r"\s*- alert(?: \"[^\"]*\")?:\s*(.+)$", line)
        if match and match.group(1).strip():
            signals.append(f"the page shows an alert: {match.group(1).strip()!r}")
    if any(line.startswith("page error:") for line in e.browser_log):
        signals.append("the page raised JavaScript errors during the step")
    if not e.page:
        signals.append("the page state at the failure was not captured")
    return signals


def render_prompt(e: FailureEvidence) -> str:
    def block(title: str, body: Any) -> str:
        return f"## {title}\n{body if body not in (None, '', [], {}) else '(none)'}\n"

    page = e.page or {}
    elements = json.dumps(page.get("elements") or [], ensure_ascii=False)
    aria = page.get("aria_snapshot") or ""
    parts = [
        block("Test case", f"{e.test_case_id}: {e.test_case_name} (plan {e.plan_id})"),
        block("Script execution", f"run {e.run_id}, status {e.status}, script v{e.script_version}\n"
                                  f"Steps: {', '.join(e.steps)}\nReason: {e.reason}"),
        block("Failed step (from the test plan)",
              f"{e.step_id}: {e.step_description}\naction: {e.step_action}, target: {e.step_target}, "
              f"value: {e.step_value}"),
        block("Expected results of the failed step (fixed, from the test plan)",
              "\n".join(f"- {r}" for r in e.expected_results)),
        block("Expected results of the whole test case", "\n".join(f"- {r}" for r in e.case_expected_results)),
        block("Error", e.error),
        block("Failed assertion", json.dumps(e.assertion, ensure_ascii=False, indent=1) if e.assertion else None),
        block("Script code of the failed step", f"```python\n{e.script_code}\n```" if e.script_code else None),
        block("Locators the script uses for this step", "\n".join(e.script_locators)),
        block("What the AI agent observed when this step passed originally", e.ai_actual_result),
        block("Page at the failure", f"URL: {page.get('url')}\nTitle: {page.get('title')}" if page else None),
        block("ARIA snapshot at the failure (field values removed)",
              aria[:MAX_ARIA_CHARS] + ("\n# truncated" if len(aria) > MAX_ARIA_CHARS else "")),
        block("Interactive elements at the failure (JSON)",
              elements[:MAX_ELEMENTS_CHARS] + (" ...truncated" if len(elements) > MAX_ELEMENTS_CHARS else "")),
        block("Browser log during the step", "\n".join(e.browser_log)),
        block("Deterministic signals", "\n".join(f"- {s}" for s in e.signals)),
        "The failure screenshot is attached." if e.screenshot and Path(e.screenshot).is_file() else
        "No screenshot is available.",
    ]
    return "\n".join(parts)


class FailureAnalyzer:
    def __init__(self, llm: Any, timeout_s: float = 180) -> None:
        self.llm = llm
        self.timeout_s = timeout_s

    async def analyze(self, evidence: FailureEvidence) -> tuple[FailureAnalysis, dict[str, Any]]:
        """Ask the configured AI model for its analysis. Returns the analysis and token usage."""
        from browser_use.llm import resolve_model
        from pydantic_ai import Agent, BinaryContent

        content: list[Any] = [render_prompt(evidence)]
        if evidence.screenshot and Path(evidence.screenshot).is_file():
            content.append(BinaryContent(data=Path(evidence.screenshot).read_bytes(), media_type="image/png"))
        try:
            model, model_settings = resolve_model(self.llm)
            analyst = Agent(model, output_type=FailureAnalysis, instructions=ANALYST_RULES,
                            model_settings=model_settings or None, retries=2)
            run = await asyncio.wait_for(analyst.run(content), timeout=self.timeout_s)
        except asyncio.TimeoutError as exc:
            raise AnalysisError(f"the AI model did not answer within {self.timeout_s:.0f}s") from exc
        except Exception as exc:
            raise AnalysisError(f"the AI model could not analyse the failure: {type(exc).__name__}: {exc}") from exc
        analysis = run.output
        analysis.automation_issue = analysis.classification in AUTOMATION_ISSUES
        if not analysis.automation_issue:
            analysis.suggested_correction = None
        usage = run.usage if hasattr(run.usage, "requests") else run.usage()
        return analysis, {"requests": usage.requests, "input_tokens": usage.input_tokens,
                          "output_tokens": usage.output_tokens}


def _assertion(assertion: AssertionFailure | None, redactor: Redactor) -> dict | None:
    if assertion is None:
        return None
    data = assertion.model_dump(mode="json")
    data["details"] = redactor.text(strip_field_values(data["details"])) if data.get("details") else None
    return data


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
