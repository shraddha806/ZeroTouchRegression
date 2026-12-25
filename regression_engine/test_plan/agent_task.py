"""Agent-ready view of a single test case.

Renders a test case into the instructions the AI browser agent receives.
Non-sensitive `{{placeholders}}` are substituted inline. Sensitive ones are
rendered as `<secret:key>` and their real values are carried separately in
`sensitive_data`, which matches Browser Use's sensitive data mechanism: the
LLM only ever sees the secret's name and types it with `type_secret('key')`.
"""

from urllib.parse import urljoin

from pydantic import BaseModel, Field, SecretStr

from regression_engine.models import ActionType, TestCase, TestDataValue, TestPlan
from regression_engine.test_plan.setup import setup_cases, setup_steps
from regression_engine.test_plan.test_data import PLACEHOLDER


class AgentStepInstruction(BaseModel):
    step_id: str
    order: int
    instruction: str
    action: ActionType | None = None
    target: str | None = None
    value: str | None = None
    navigate_url: str | None = Field(None, description="Absolute URL for navigate steps.")
    expected_result: str | None = None
    failure_conditions: list[str] = Field(default_factory=list)
    on_failure: list[str] = Field(default_factory=list)


class AgentTask(BaseModel):
    plan_id: str
    suite_name: str
    test_case_id: str
    test_case_name: str
    start_url: str
    preconditions: list[str] = Field(default_factory=list)
    test_data_notes: list[str] = Field(default_factory=list)
    expected_results: list[str] = Field(default_factory=list)
    steps: list[AgentStepInstruction] = Field(default_factory=list)
    setup_steps: list[AgentStepInstruction] = Field(
        default_factory=list,
        description="Earlier plan steps that reach this case's preconditions. Executed before the case steps.",
    )
    sensitive_data: dict[str, SecretStr] = Field(default_factory=dict, repr=False)

    def sensitive_data_for_agent(self) -> dict[str, str]:
        return {key: value.get_secret_value() for key, value in self.sensitive_data.items()}

    def prompt(self) -> str:
        lines = [
            f'You are executing regression test case "{self.test_case_name}" ({self.test_case_id}) '
            f'from test suite "{self.suite_name}".',
            f"Start at: {self.start_url}",
        ]
        if self.preconditions:
            lines += ["", "Preconditions (assume these already hold unless a step says otherwise):"]
            lines += [f"- {p}" for p in self.preconditions]
        if self.test_data_notes:
            lines += ["", "Test data from the plan. Use these values; do not invent others:"]
            lines += [f"- {note}" for note in self.test_data_notes]
        if self.setup_steps:
            lines += ["", "Precondition setup from earlier test cases of this plan. Perform these first:"]
            for step in self.setup_steps:
                lines.append(f"- [{step.step_id}] {step.instruction}")
                if step.expected_result:
                    lines.append(f"  Expected: {step.expected_result}")
        lines += ["", "Perform these steps exactly in order. Do not skip, reorder or add steps."]
        for step in self.steps:
            lines.append(f"{step.order}. [{step.step_id}] {step.instruction}")
            if step.expected_result:
                lines.append(f"   Expected: {step.expected_result}")
        if self.expected_results:
            lines += ["", "Overall expected results:"]
            lines += [f"- {r}" for r in self.expected_results]
        lines += [
            "",
            "If a step cannot be performed or an expected result is not met, stop and report "
            "the step ID and the reason. Do not work around application errors.",
        ]
        return "\n".join(lines)


def _notes(case: TestCase) -> list[str]:
    notes = case.metadata.get("test_data_notes")
    if isinstance(notes, list):
        return [str(note) for note in notes if str(note).strip()]
    if isinstance(notes, str) and notes.strip():
        return [notes.strip()]
    return []


def _meta_lines(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    return [str(value)]


def _render(text: str | None, data: dict[str, TestDataValue]) -> str | None:
    if text is None:
        return None

    def replace(match) -> str:
        entry = data.get(match.group(1))
        if entry is None or entry.is_missing:
            return match.group(0)
        return f"<secret:{entry.key}>" if entry.sensitive else entry.reveal()

    return PLACEHOLDER.sub(replace, text)


def _instruction(description: str, action: ActionType | None, target: str | None, value: str | None, base_url: str) -> str:
    details = []
    if action is not None:
        details.append(f"action: {action.value}")
    if target:
        details.append(f"element: {target}")
    if value:
        shown = urljoin(base_url, value) if action == ActionType.NAVIGATE else value
        details.append(f"{'url' if action == ActionType.NAVIGATE else 'value'}: {shown}")
    return f"{description} ({'; '.join(details)})" if details else description


def _instructions(plan: TestPlan, case: TestCase, id_prefix: str = "") -> tuple[list[AgentStepInstruction], set[str]]:
    data = plan.effective_test_data(case)
    base_url = plan.application_url or ""
    referenced = {
        key
        for step in case.steps
        for text in (step.description, step.target, step.value, step.expected_result)
        if text
        for key in PLACEHOLDER.findall(text)
    }
    steps = []
    for step in case.steps:
        target = _render(step.target, data)
        value = _render(step.value, data)
        navigate_url = None
        if step.action == ActionType.NAVIGATE and value and not PLACEHOLDER.search(value) and "<secret:" not in value:
            navigate_url = urljoin(base_url, value)
        steps.append(
            AgentStepInstruction(
                step_id=f"{id_prefix}{step.id}" if not id_prefix else f"{id_prefix}-{step.id}",
                order=step.order,
                instruction=_instruction(_render(step.description, data), step.action, target, value, base_url),
                action=step.action,
                target=target,
                value=value,
                navigate_url=navigate_url,
                expected_result=_render(step.expected_result, data),
                failure_conditions=_meta_lines(step.metadata.get("failure_conditions")),
                on_failure=_meta_lines(step.metadata.get("on_failure")),
            )
        )
    return steps, referenced


def build_agent_task(plan: TestPlan, case: TestCase) -> AgentTask:
    """Build the agent task for one test case. Assumes the plan passed validation."""
    base_url = plan.application_url or ""
    steps, referenced = _instructions(plan, case)
    setup = []
    for setup_id, other, _step in setup_steps(plan, case):
        rendered, keys = _instructions(plan, other, id_prefix=f"SETUP-{other.id}")
        match = next(item for item in rendered if item.step_id == setup_id)
        setup.append(match)
        referenced |= keys

    data = {}
    for other in setup_cases(plan, case):
        data = {**data, **plan.effective_test_data(other)}
    data = {**data, **plan.effective_test_data(case)}

    return AgentTask(
        plan_id=plan.plan_id,
        suite_name=plan.suite.name,
        test_case_id=case.id,
        test_case_name=case.name or case.id,
        start_url=base_url,
        preconditions=[*plan.preconditions, *case.preconditions],
        test_data_notes=[_render(note, data) or note for note in _notes(case)],
        expected_results=[_render(r, data) for r in case.expected_results],
        steps=steps,
        setup_steps=setup,
        sensitive_data={
            key: entry.value
            for key, entry in data.items()
            if key in referenced and entry.sensitive and entry.value is not None
        },
    )
