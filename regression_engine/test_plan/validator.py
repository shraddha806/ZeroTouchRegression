"""Test plan validation.

Checks a normalized `TestPlan` for information that is missing (errors that
block execution) or ambiguous (warnings the AI agent may misinterpret),
before a browser is launched. It reports problems; it never edits the plan.
"""

import re
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from regression_engine.models import ActionType, DataSource, Severity, TestCase, TestPlan, ValidationIssue
from regression_engine.test_plan.test_data import find_placeholders, override_env_name

ACTIONS_NEEDING_VALUE = {
    ActionType.FILL,
    ActionType.SELECT,
    ActionType.PRESS,
    ActionType.ASSERT_TEXT,
    ActionType.ASSERT_URL,
    ActionType.NAVIGATE,
}
ACTIONS_NEEDING_TARGET = {ActionType.CLICK, ActionType.FILL, ActionType.SELECT, ActionType.HOVER}
ASSERT_ACTIONS = {ActionType.ASSERT_VISIBLE, ActionType.ASSERT_TEXT, ActionType.ASSERT_URL}

VAGUE_WORDING = re.compile(
    r"\b(etc|and so on|as needed|as required|if needed|appropriate(ly)?|accordingly|something|somehow"
    r"|some (?:data|value|field|button)|tbd|todo|fixme)\b|\.\.\.|\?\s*$",
    re.IGNORECASE,
)
MIN_STEP_WORDS = 3


class ValidationResult(BaseModel):
    plan_id: str
    source_path: str | None = None
    issues: list[ValidationIssue] = Field(default_factory=list)

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == Severity.ERROR]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == Severity.WARNING]

    @property
    def is_valid(self) -> bool:
        return not self.errors


class TestPlanValidator:
    def validate(self, plan: TestPlan) -> ValidationResult:
        self._issues: list[ValidationIssue] = list(plan.load_issues)
        self._check_application_url(plan)
        if not plan.test_cases:
            self._add(Severity.ERROR, "test_cases", "Plan contains no test cases to execute.")
        self._check_duplicates([c.id for c in plan.test_cases], "test_cases", "test case")
        for case in plan.test_cases:
            self._check_case(plan, case)
        self._check_plain_text_secrets(plan.test_data, "test_data")
        return ValidationResult(plan_id=plan.plan_id, source_path=plan.source_path, issues=self._issues)

    def _check_application_url(self, plan: TestPlan) -> None:
        if not plan.application_url:
            self._add(
                Severity.ERROR,
                "application_url",
                "No application URL in the plan and ZTR_BASE_URL is not set.",
            )
            return
        parsed = urlparse(plan.application_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            self._add(Severity.ERROR, "application_url", f"'{plan.application_url}' is not a valid http(s) URL.")

    def _check_case(self, plan: TestPlan, case: TestCase) -> None:
        path = f"test_cases[{case.id}]"
        if not case.name:
            self._add(Severity.WARNING, f"{path}.name", "Test case has no name.")
        if not case.steps:
            self._add(Severity.ERROR, f"{path}.steps", "Test case has no steps.")
            return
        self._check_duplicates([s.id for s in case.steps], f"{path}.steps", "step")

        has_expectation = bool(case.expected_results) or any(
            s.expected_result or s.action in ASSERT_ACTIONS for s in case.steps
        )
        if not has_expectation:
            self._add(
                Severity.WARNING,
                f"{path}.expected_results",
                "No expected results at test case or step level; pass/fail criteria are unclear.",
            )

        data = plan.effective_test_data(case)
        for step in case.steps:
            step_path = f"{path}.steps[{step.id}]"
            self._check_step_wording(step.description, step_path)
            if step.expected_result is None and "\n" not in (step.description or ""):
                self._add(
                    Severity.WARNING,
                    f"{step_path}.description",
                    "Step has no action list and no expected result; the agent will only see the step title.",
                )
            if step.action in ACTIONS_NEEDING_VALUE and not step.value:
                self._add(Severity.ERROR, f"{step_path}.value", f"'{step.action.value}' step has no value.")
            if step.action in ACTIONS_NEEDING_TARGET and not step.target:
                self._add(
                    Severity.WARNING,
                    f"{step_path}.target",
                    f"'{step.action.value}' step names no target element; the agent must infer it from the description.",
                )
            for text in (step.description, step.target, step.value, step.expected_result):
                for key in find_placeholders(text):
                    self._check_reference(key, data, step_path)

        self._check_plain_text_secrets(case.test_data, f"{path}.test_data")

    def _check_step_wording(self, description: str, path: str) -> None:
        if not description:
            self._add(Severity.ERROR, f"{path}.description", "Step has no description.")
            return
        if len(description.split()) < MIN_STEP_WORDS:
            self._add(Severity.WARNING, f"{path}.description", f"Step description '{description}' is too short to be unambiguous.")
        match = VAGUE_WORDING.search(description)
        if match:
            self._add(
                Severity.WARNING,
                f"{path}.description",
                f"Step description contains vague wording ('{match.group(0).strip()}'): '{description}'.",
            )

    def _check_reference(self, key: str, data: dict, path: str) -> None:
        entry = data.get(key)
        if entry is None:
            self._add(Severity.ERROR, path, f"Placeholder '{{{{{key}}}}}' has no matching test data.")
        elif entry.is_missing:
            if entry.source == DataSource.ENV_REFERENCE:
                hint = f"set environment variable(s) {entry.env_var}"
            else:
                hint = f"provide it in the plan or set {override_env_name(key)}"
            self._add(Severity.ERROR, path, f"Test data '{key}' has no value; {hint}.")

    def _check_plain_text_secrets(self, data: dict, path: str) -> None:
        for key, entry in data.items():
            if entry.sensitive and entry.source == DataSource.PLAN and not entry.is_missing:
                self._add(
                    Severity.WARNING,
                    f"{path}.{key}",
                    f"Sensitive value is stored in plain text in the plan; "
                    f"set {override_env_name(key)} in the environment to supply it instead.",
                )

    def _check_duplicates(self, ids: list[str], path: str, label: str) -> None:
        seen: set[str] = set()
        for item in ids:
            folded = item.casefold()
            if folded in seen:
                self._add(Severity.ERROR, path, f"Duplicate {label} ID '{item}'.")
            seen.add(folded)

    def _add(self, severity: Severity, path: str, message: str) -> None:
        self._issues.append(ValidationIssue(severity=severity, path=path, message=message))
