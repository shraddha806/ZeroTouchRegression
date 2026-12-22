"""Maps Zero Touch test plan JSON onto the internal `TestPlan` model.

Keys are converted to snake_case first (`testCases`, `Test Cases` and
`test-cases` all become `test_cases`) and then matched against the alias
lists below, so the exact Zero Touch key names only need to appear in one
place. Fields that are not recognized are preserved in `metadata`; nothing
from the source plan is silently dropped. Gaps found while mapping (missing
IDs, unknown action names, unsupported shapes) are recorded as load issues
for the validator to report.
"""

import re
from collections.abc import Mapping
from typing import Any

from regression_engine.models import (
    ActionType,
    Severity,
    TestCase,
    TestPlan,
    TestStep,
    TestSuite,
    ValidationIssue,
)
from regression_engine.test_plan.test_data import ENV_REFERENCE, TestDataResolver

SUITE_CONTAINERS = ("test_suite", "suite", "test_plan", "plan")
SUITE_ID = ("suite_id", "test_suite_id", "plan_id", "test_plan_id", "id")
SUITE_NAME = ("suite_name", "test_suite_name", "plan_name", "test_plan_name", "name", "title")
SUITE_DESCRIPTION = ("description", "summary", "objective", "scope")
VERSION = ("version",)
APP_URL = ("application_url", "app_url", "base_url", "url", "target_url", "website_url", "environment_url")
URL_CONTAINERS = ("environment", "application", "app", "target")
TEST_CASES = ("test_cases", "cases", "tests", "test_scenarios", "scenarios")
PRECONDITIONS = ("preconditions", "pre_conditions", "prerequisites", "pre_requisites")
TEST_DATA = ("test_data", "data", "input_data", "variables", "parameters")

CASE_ID = ("test_case_id", "case_id", "tc_id", "id")
CASE_NAME = ("test_case_name", "case_name", "name", "title", "summary", "scenario")
CASE_DESCRIPTION = ("description", "objective", "purpose")
PRIORITY = ("priority", "severity")
TAGS = ("tags", "labels", "categories")
CASE_EXPECTED = ("expected_results", "expected_result", "expected_outcome", "expected", "acceptance_criteria")
STEPS = ("steps", "test_steps")

STEP_ID = ("step_id", "id", "step_number", "step_no", "number")
STEP_DESCRIPTION = ("description", "step_description", "instruction", "step", "details", "name", "action")
STEP_ACTION = ("action_type", "action", "type")
STEP_TARGET = ("target", "element", "field", "locator_hint")
STEP_VALUE = ("value", "input", "input_value", "input_data", "data", "text", "url")
STEP_EXPECTED = ("expected_result", "expected", "expected_outcome", "expected_behavior", "expected_behaviour")
STEP_TIMEOUT = ("timeout_ms", "timeout")

ACTION_ALIASES: dict[str, ActionType] = {
    **{a.value: a for a in ActionType},
    "goto": ActionType.NAVIGATE, "open": ActionType.NAVIGATE, "visit": ActionType.NAVIGATE,
    "navigate_to": ActionType.NAVIGATE, "open_url": ActionType.NAVIGATE,
    "tap": ActionType.CLICK, "press_button": ActionType.CLICK,
    "type": ActionType.FILL, "enter": ActionType.FILL, "input": ActionType.FILL, "enter_text": ActionType.FILL,
    "choose": ActionType.SELECT, "select_option": ActionType.SELECT,
    "press_key": ActionType.PRESS, "keypress": ActionType.PRESS,
    "wait_for": ActionType.WAIT,
    "verify_visible": ActionType.ASSERT_VISIBLE, "assert_element": ActionType.ASSERT_VISIBLE,
    "verify_text": ActionType.ASSERT_TEXT, "assert_contains": ActionType.ASSERT_TEXT,
    "verify_url": ActionType.ASSERT_URL,
}

STEP_NUMBERING = re.compile(r"^\s*(?:step\s*)?\d+\s*[.):\-]\s*", re.IGNORECASE)


def to_snake(key: str) -> str:
    key = re.sub(r"[\s\-]+", "_", str(key).strip())
    key = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key)
    key = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", key)
    return key.lower()


class _Fields:
    """Snake-cased view of a JSON object that tracks which keys were consumed."""

    def __init__(self, raw: Mapping[str, Any]) -> None:
        self.data = {to_snake(k): v for k, v in raw.items()}
        self.consumed: set[str] = set()

    def pick(self, aliases: tuple[str, ...], kinds: tuple[type, ...] | None = None) -> Any:
        for alias in aliases:
            value = self.data.get(alias)
            if alias in self.consumed or value is None or value == "":
                continue
            if kinds and (not isinstance(value, kinds) or isinstance(value, bool)):
                continue
            self.consumed.add(alias)
            return value
        return None

    def rest(self) -> dict[str, Any]:
        return {k: v for k, v in self.data.items() if k not in self.consumed}


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        lines = [STEP_NUMBERING.sub("", line).strip(" -*\u2022\t") for line in value.splitlines()]
        return [line for line in lines if line]
    if isinstance(value, list):
        items: list[str] = []
        for item in value:
            if isinstance(item, dict):
                fields = _Fields(item)
                item = fields.pick(("description", "text", "name", "value", "condition", "result"), (str,))
            items.extend(_string_list(item))
        return items
    return [str(value)]


class PlanNormalizer:
    def __init__(self, resolver: TestDataResolver, default_application_url: str | None = None) -> None:
        self.resolver = resolver
        self.default_application_url = default_application_url

    def normalize(self, raw: Any, source_name: str) -> TestPlan:
        self.issues: list[ValidationIssue] = []
        self.env_refs: dict[str, str] = {}

        root = self._unwrap(raw, source_name)
        top = _Fields(root)
        for container in SUITE_CONTAINERS:
            nested = top.data.get(container)
            if isinstance(nested, dict):
                siblings = {k: v for k, v in top.data.items() if k != container}
                top = _Fields({**siblings, **nested})
                break

        suite = TestSuite(
            id=_text(top.pick(SUITE_ID, (str, int))) or source_name,
            name=_text(top.pick(SUITE_NAME, (str,))) or source_name,
            description=_text(top.pick(SUITE_DESCRIPTION, (str,))),
            version=_text(top.pick(VERSION, (str, int, float))),
        )
        if suite.name == source_name:
            self._issue(Severity.WARNING, "suite.name", f"No suite name found; using file name '{source_name}'.")

        application_url, url_source = self._application_url(top)
        preconditions = _string_list(top.pick(PRECONDITIONS))
        raw_plan_data = self._raw_test_data(top.pick(TEST_DATA), "test_data")

        raw_cases = top.pick(TEST_CASES, (list,))
        if raw_cases is None:
            self._issue(Severity.ERROR, "test_cases", "No test cases found in the plan.")
            raw_cases = []

        cases = [self._case(item, index) for index, item in enumerate(raw_cases)]

        for name, var in self.env_refs.items():
            raw_plan_data.setdefault(name, f"${{{var}}}")

        suite.metadata = top.rest()
        return TestPlan(
            suite=suite,
            application_url=application_url,
            application_url_source=url_source,
            preconditions=preconditions,
            test_data=self.resolver.resolve(raw_plan_data),
            test_cases=cases,
            load_issues=self.issues,
        )

    def _unwrap(self, raw: Any, source_name: str) -> dict[str, Any]:
        if isinstance(raw, list):
            return {"name": source_name, "test_cases": raw}
        if not isinstance(raw, dict):
            raise ValueError("Top-level JSON value must be an object or a list of test cases.")
        suites = _Fields(raw).pick(("test_suites", "suites", "test_plans"), (list,))
        if suites is not None:
            if len(suites) != 1 or not isinstance(suites[0], dict):
                raise ValueError(
                    f"File contains {len(suites)} test suites; only one suite per file is supported."
                )
            return suites[0]
        return raw

    def _application_url(self, top: _Fields) -> tuple[str | None, str | None]:
        url = top.pick(APP_URL, (str,))
        if url is None:
            for container in URL_CONTAINERS:
                nested = top.data.get(container)
                if isinstance(nested, dict):
                    url = _Fields(nested).pick(APP_URL, (str,))
                    if url:
                        break
        if url:
            return url.strip(), "plan"
        if self.default_application_url:
            self._issue(
                Severity.INFO,
                "application_url",
                f"Plan has no application URL; using ZTR_BASE_URL ({self.default_application_url}).",
            )
            return self.default_application_url, "env"
        return None, None

    def _raw_test_data(self, value: Any, path: str) -> dict[str, Any]:
        if value is None:
            return {}
        if isinstance(value, dict):
            return dict(value)
        if isinstance(value, list) and all(isinstance(i, dict) for i in value):
            pairs = {}
            for item in value:
                fields = _Fields(item)
                key = fields.pick(("key", "name", "field", "variable"), (str,))
                if key is None:
                    break
                entry = fields.pick(("value", "data"))
                if "sensitive" in fields.data:
                    entry = {"value": entry, "sensitive": bool(fields.data["sensitive"])}
                pairs[key] = entry
            else:
                return pairs
        self._issue(Severity.WARNING, path, "Unsupported test data format; expected an object or key/value list.")
        return {}

    def _case(self, raw: Any, index: int) -> TestCase:
        fallback_id = f"TC-{index + 1:03d}"
        if not isinstance(raw, dict):
            self._issue(Severity.ERROR, f"test_cases[{index}]", "Test case is not a JSON object.")
            return TestCase(id=fallback_id, name="")

        fields = _Fields(raw)
        case_id = _text(fields.pick(CASE_ID, (str, int)))
        if case_id is None:
            case_id = fallback_id
            self._issue(Severity.WARNING, f"test_cases[{index}]", f"Test case has no ID; assigned '{case_id}'.")
        path = f"test_cases[{case_id}]"

        name = _text(fields.pick(CASE_NAME, (str,))) or ""
        description = _text(fields.pick(CASE_DESCRIPTION, (str,)))
        priority = _text(fields.pick(PRIORITY, (str, int)))
        tags_raw = fields.pick(TAGS)
        tags = [t.strip() for t in tags_raw.split(",")] if isinstance(tags_raw, str) else _string_list(tags_raw)
        preconditions = _string_list(fields.pick(PRECONDITIONS))
        raw_data = self._raw_test_data(fields.pick(TEST_DATA, (dict, list)), f"{path}.test_data")
        expected = _string_list(fields.pick(CASE_EXPECTED))

        raw_steps = fields.pick(STEPS, (list,))
        if raw_steps is None:
            raw_steps = []
        steps = [self._step(item, i, path) for i, item in enumerate(raw_steps)]

        return TestCase(
            id=case_id,
            name=name,
            description=description,
            priority=priority,
            tags=[t for t in tags if t],
            preconditions=preconditions,
            test_data=self.resolver.resolve(raw_data),
            expected_results=expected,
            steps=steps,
            metadata=fields.rest(),
        )

    def _step(self, raw: Any, index: int, case_path: str) -> TestStep:
        fallback_id = f"S{index + 1}"
        if isinstance(raw, str):
            return TestStep(
                id=fallback_id,
                order=index + 1,
                description=self._env_to_placeholder(STEP_NUMBERING.sub("", raw).strip()) or "",
            )
        if not isinstance(raw, dict):
            self._issue(Severity.ERROR, f"{case_path}.steps[{index}]", "Step is neither text nor a JSON object.")
            return TestStep(id=fallback_id, order=index + 1, description="")

        fields = _Fields(raw)
        step_id = _text(fields.pick(STEP_ID, (str, int)) or fields.pick(("step",), (int,))) or fallback_id
        path = f"{case_path}.steps[{step_id}]"

        action_raw = _text(fields.pick(STEP_ACTION, (str,)))
        action = ACTION_ALIASES.get(to_snake(action_raw)) if action_raw else None
        description = _text(fields.pick(STEP_DESCRIPTION, (str,)))
        if action_raw and action is None:
            if description is None and len(action_raw.split()) > 1:
                description = action_raw
            else:
                self._issue(Severity.WARNING, f"{path}.action", f"Unknown action '{action_raw}'; ignoring it.")
        if description is None and action is not None:
            description = action.value.replace("_", " ")

        timeout = fields.pick(STEP_TIMEOUT, (int, float))
        return TestStep(
            id=step_id,
            order=index + 1,
            description=self._env_to_placeholder(description) or "",
            action=action,
            target=self._env_to_placeholder(_text(fields.pick(STEP_TARGET, (str,)))),
            value=self._env_to_placeholder(_text(fields.pick(STEP_VALUE, (str, int, float)))),
            expected_result=self._env_to_placeholder(_text(fields.pick(STEP_EXPECTED, (str,)))),
            timeout_ms=int(timeout) if timeout is not None else None,
            metadata=fields.rest(),
        )

    def _env_to_placeholder(self, text: str | None) -> str | None:
        """Replace `${VAR}` in step text with `{{VAR}}` backed by an env-sourced test data entry."""
        if not text:
            return text

        def replace(match: re.Match[str]) -> str:
            self.env_refs[match.group(1)] = match.group(1)
            return "{{" + match.group(1) + "}}"

        return ENV_REFERENCE.sub(replace, text)

    def _issue(self, severity: Severity, path: str, message: str) -> None:
        self.issues.append(ValidationIssue(severity=severity, path=path, message=message))
