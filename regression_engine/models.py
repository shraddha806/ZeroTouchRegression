"""Data contracts shared by every module.

These models define the JSON shape of test plans (input from Zero Touch)
and execution reports (output of this engine). Modules exchange these
objects rather than raw dicts.
"""

from collections.abc import Sequence
from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_serializer


# ---------------------------------------------------------------------------
# Validation issues (shared by the reader, validator and later stages)
# ---------------------------------------------------------------------------

class Severity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class ValidationIssue(BaseModel):
    severity: Severity
    path: str = Field(..., description="Location in the plan, e.g. 'test_cases[TC-1].steps[S2].value'.")
    message: str


# ---------------------------------------------------------------------------
# Test plan (input)
# ---------------------------------------------------------------------------

class ActionType(str, Enum):
    NAVIGATE = "navigate"
    CLICK = "click"
    FILL = "fill"
    SELECT = "select"
    HOVER = "hover"
    PRESS = "press"
    WAIT = "wait"
    ASSERT_VISIBLE = "assert_visible"
    ASSERT_TEXT = "assert_text"
    ASSERT_URL = "assert_url"


class DataSource(str, Enum):
    PLAN = "plan"
    ENV_REFERENCE = "env_reference"
    ENV_OVERRIDE = "env_override"


class TestDataValue(BaseModel):
    """One test data entry. Values are held as secrets; sensitive ones serialize masked."""

    key: str
    value: SecretStr | None = None
    sensitive: bool = False
    source: DataSource = DataSource.PLAN
    env_var: str | None = Field(None, description="Environment variable the value came from, if any.")

    @property
    def is_missing(self) -> bool:
        return self.value is None

    def reveal(self) -> str | None:
        return None if self.value is None else self.value.get_secret_value()

    def display(self) -> str:
        if self.value is None:
            return "<missing>"
        return "****" if self.sensitive else self.value.get_secret_value()

    @field_serializer("value")
    def _serialize_value(self, value: SecretStr | None) -> str | None:
        return None if value is None else self.display()


class TestStep(BaseModel):
    id: str
    order: int
    description: str = Field(..., description="Natural-language instruction as written in the plan.")
    action: ActionType | None = Field(None, description="Structured action, when the plan provides one.")
    target: str | None = Field(None, description="Human description of the element, e.g. 'Login button'.")
    value: str | None = Field(None, description="Input text, URL, key name, etc. May contain {{placeholders}}.")
    expected_result: str | None = None
    timeout_ms: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class TestCase(BaseModel):
    id: str
    name: str
    description: str | None = None
    priority: str | None = None
    tags: list[str] = Field(default_factory=list)
    preconditions: list[str] = Field(default_factory=list)
    test_data: dict[str, TestDataValue] = Field(default_factory=dict)
    expected_results: list[str] = Field(default_factory=list)
    steps: list[TestStep] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class TestSuite(BaseModel):
    id: str
    name: str
    description: str | None = None
    version: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class TestCaseSelectionError(ValueError):
    pass


class TestPlan(BaseModel):
    """Normalized, source-format-independent representation of one Zero Touch test plan."""

    suite: TestSuite
    application_url: str | None = None
    application_url_source: str | None = Field(None, description="'plan' or 'env' (ZTR_BASE_URL fallback).")
    preconditions: list[str] = Field(default_factory=list)
    test_data: dict[str, TestDataValue] = Field(default_factory=dict)
    test_cases: list[TestCase] = Field(default_factory=list)
    suite_cases: list[TestCase] = Field(
        default_factory=list,
        description="Every case from the plan file. Kept when --case filters test_cases, so setup and fingerprints stay stable.",
    )
    source_path: str | None = None
    load_issues: list[ValidationIssue] = Field(default_factory=list)

    @property
    def plan_id(self) -> str:
        return self.suite.id

    def effective_test_data(self, test_case: TestCase) -> dict[str, TestDataValue]:
        """Plan-level test data overlaid with the test case's own data."""
        return {**self.test_data, **test_case.test_data}

    def get_test_case(self, case_id: str) -> TestCase:
        for case in self.test_cases:
            if case.id.casefold() == case_id.casefold():
                return case
        raise TestCaseSelectionError(f"Test case '{case_id}' not found in plan '{self.plan_id}'.")

    def select(
        self,
        case_ids: Sequence[str] | None = None,
        tags: Sequence[str] | None = None,
        strict: bool = True,
    ) -> "TestPlan":
        """Return a copy containing only the matching test cases (all of them if no filter is given).

        With `strict`, unknown case IDs raise `TestCaseSelectionError`.
        """
        cases = self.test_cases
        if case_ids:
            wanted = {c.casefold() for c in case_ids}
            if strict:
                known = {c.id.casefold() for c in cases}
                unknown = sorted(c for c in case_ids if c.casefold() not in known)
                if unknown:
                    raise TestCaseSelectionError(
                        f"Test case(s) not found in plan '{self.plan_id}': {', '.join(unknown)}"
                    )
            cases = [c for c in cases if c.id.casefold() in wanted]
        if tags:
            wanted_tags = {t.casefold() for t in tags}
            cases = [c for c in cases if wanted_tags & {t.casefold() for t in c.tags}]
        # Setup and fingerprints need the cases that were filtered out.
        return self.model_copy(update={"test_cases": cases, "suite_cases": self.suite_cases or list(self.test_cases)})


# ---------------------------------------------------------------------------
# DOM capture and locators (consumed by the Playwright script generator)
# ---------------------------------------------------------------------------

LOCATOR_SCHEMA_VERSION = "1.0"


class LocatorStrategy(str, Enum):
    ROLE = "role"
    LABEL = "label"
    PLACEHOLDER = "placeholder"
    TEST_ID = "test_id"
    CSS = "css"
    XPATH = "xpath"


LOCATOR_PRIORITY = [
    LocatorStrategy.ROLE,
    LocatorStrategy.LABEL,
    LocatorStrategy.PLACEHOLDER,
    LocatorStrategy.TEST_ID,
    LocatorStrategy.CSS,
    LocatorStrategy.XPATH,
]


class VerifiedBy(str, Enum):
    PLAYWRIGHT = "playwright"
    IN_PAGE = "in_page"


class LocatorCandidate(BaseModel):
    """One way to find an element, in a form any Playwright script can use."""

    strategy: LocatorStrategy
    args: dict[str, Any] = Field(description="Structured arguments, e.g. {'role': 'button', 'name': 'Save', 'exact': true}.")
    playwright_python: str
    playwright_js: str
    match_count: int | None = None
    unique: bool = False
    verified_by: VerifiedBy = VerifiedBy.IN_PAGE
    stable: bool = True
    notes: str | None = None
    rank: int = 0


class ElementDescriptor(BaseModel):
    """What was observed about an element. Never contains field values."""

    model_config = ConfigDict(extra="ignore")

    tag: str
    type: str | None = None
    role: str | None = None
    accessible_name: str | None = None
    label: str | None = None
    placeholder: str | None = None
    text: str | None = None
    test_id: str | None = None
    test_id_attribute: str | None = None
    id: str | None = None
    id_stable: bool | None = None
    name: str | None = None
    title: str | None = None
    alt: str | None = None
    href: str | None = None
    attributes: dict[str, str] = Field(default_factory=dict)
    classes: list[str] = Field(default_factory=list)
    form: str | None = None
    visible: bool | None = None
    enabled: bool | None = None
    checked: bool | None = None
    selected_option: dict[str, str] | None = None
    value_present: bool | None = None
    sensitive: bool = False
    in_iframe: bool = False
    css_path: str | None = None
    xpath: str | None = None
    bounding_box: dict[str, float] | None = None


class CapturedElement(BaseModel):
    ref: str
    page_url: str | None = None
    descriptor: ElementDescriptor
    locators: list[LocatorCandidate] = Field(default_factory=list)
    recommended: LocatorCandidate | None = None
    needs_review: bool = False
    used_in_steps: list[str] = Field(default_factory=list)


class InteractionSource(str, Enum):
    RECORDED = "recorded"
    AGENT_REPORTED = "agent_reported"


class Interaction(BaseModel):
    sequence: int
    step_id: str
    action: str = Field(description="click, fill, select, check, uncheck, choose, press, submit or verify.")
    element_ref: str | None = None
    events: list[str] = Field(default_factory=list)
    page_url: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    trusted: bool | None = None
    source: InteractionSource = InteractionSource.RECORDED


class StepLocatorRecord(BaseModel):
    step_id: str
    order: int
    description: str = Field(description="The step description as written in the plan.")
    action: str | None = None
    target: str | None = None
    value_template: str | None = Field(None, description="The step value as written in the plan, placeholders unresolved.")
    expected_result: str | None = None
    executed_by: str | None = None
    status: str | None = None
    url_before: str | None = None
    url_after: str | None = None
    dom_snapshot: str | None = None
    interactions: list[Interaction] = Field(default_factory=list)
    agent_actions: list[dict[str, Any]] = Field(default_factory=list, description="What the agent reported doing (no values).")


class LocatorMap(BaseModel):
    """`locators.json`: every element a test case used, with ranked locators, keyed to its steps."""

    schema_version: str = LOCATOR_SCHEMA_VERSION
    run_id: str
    plan_id: str
    test_case_id: str
    test_case_name: str
    application_url: str | None = None
    generated_at: datetime | None = None
    locator_priority: list[LocatorStrategy] = Field(default_factory=lambda: list(LOCATOR_PRIORITY))
    steps: list[StepLocatorRecord] = Field(default_factory=list)
    elements: dict[str, CapturedElement] = Field(default_factory=dict)


class DomSnapshot(BaseModel):
    label: str
    step_id: str | None = None
    url: str | None = None
    title: str | None = None
    captured_at: datetime
    interactive_elements: list[ElementDescriptor] = Field(default_factory=list)
    truncated: bool = False
    aria_snapshot: str | None = None


# ---------------------------------------------------------------------------
# Execution and report (output)
# ---------------------------------------------------------------------------

class Status(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    RECOVERED = "recovered"
    SKIPPED = "skipped"
    ERROR = "error"


FINAL_STATUSES = {Status.PASSED, Status.FAILED, Status.RECOVERED, Status.SKIPPED, Status.ERROR}


class ExecutedBy(str, Enum):
    AGENT = "agent"
    ENGINE = "engine"


class ElementRef(BaseModel):
    """An element the agent interacted with or verified, as reported by the agent."""

    description: str | None = None
    role: str | None = None
    accessible_name: str | None = None
    tag: str | None = None
    text: str | None = None
    attributes: dict[str, str] = Field(default_factory=dict)
    css_selector: str | None = None


class ActionRecord(BaseModel):
    sequence: int
    action: str
    target: str | None = None
    value: str | None = None
    outcome: str | None = None
    executed_by: ExecutedBy = ExecutedBy.AGENT


class AgentCell(BaseModel):
    """One block of code the AI agent ran in the browser, with its (truncated) output."""

    index: int
    code: str
    output: str | None = None


class ExpectationCheck(BaseModel):
    expected: str
    actual: str | None = None
    met: bool | None = None
    method: str = Field("agent", description="'agent', 'url_check' or 'text_check'.")


class FailureClassification(str, Enum):
    LOCATOR_CHANGE = "locator_change"          # the element is there but the script's locator no longer finds it
    TIMING = "timing"                          # the script acted or checked before the application was ready
    BROWSER_STATE = "browser_state"            # unexpected dialog, popup, tab, overlay, focus or leftover page state
    APPLICATION_DEFECT = "application_defect"  # the application does not meet the expected result
    TEST_DATA = "test_data"                    # the test data is wrong, missing or not accepted
    ENVIRONMENT = "environment"                # application, network or browser unavailable or misconfigured
    UNKNOWN = "unknown"


AUTOMATION_ISSUES = {FailureClassification.LOCATOR_CHANGE, FailureClassification.TIMING, FailureClassification.BROWSER_STATE}


class FailureAnalysis(BaseModel):
    """The AI model's analysis of a failed script execution (also its structured output schema)."""

    classification: FailureClassification = Field(description="The most likely cause, judged from the evidence.")
    confidence: Literal["high", "medium", "low"]
    automation_issue: bool = Field(description="True only for locator_change, timing or browser_state.")
    summary: str = Field(description="What went wrong, in one or two sentences.")
    evidence: list[str] = Field(default_factory=list, description="The facts from the evidence that support the classification.")
    suggested_correction: str | None = Field(
        None, description="For automation issues: the concrete script change (locator, wait, dialog handling). "
        "Never a change to an expected result or assertion. Null otherwise."
    )
    affected_step_id: str | None = None


class StepResult(BaseModel):
    step_id: str
    order: int = 0
    description: str = ""
    action: str | None = None
    status: Status = Status.PENDING
    executed_by: ExecutedBy | None = None
    expected_result: str | None = None
    actual_result: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int = 0
    url_before: str | None = None
    url_after: str | None = None
    page_title: str | None = None
    actions: list[ActionRecord] = Field(default_factory=list)
    elements: list[ElementRef] = Field(default_factory=list)
    checks: list[ExpectationCheck] = Field(default_factory=list)
    page_events: list[str] = Field(default_factory=list)
    screenshots: list[str] = Field(default_factory=list)
    agent_status: str | None = None
    agent_turns: int = 0
    agent_cells: list[AgentCell] = Field(default_factory=list)
    element_refs: list[str] = Field(default_factory=list, description="Keys into locators.json 'elements'.")
    dom_snapshot: str | None = None
    error: str | None = None


class TestCaseResult(BaseModel):
    run_id: str
    plan_id: str
    test_case_id: str
    name: str
    status: Status = Status.PENDING
    application_url: str | None = None
    started_at: datetime
    finished_at: datetime | None = None
    duration_ms: int = 0
    browser: dict[str, Any] = Field(default_factory=dict)
    step_results: list[StepResult] = Field(default_factory=list)
    setup_step_results: list[StepResult] = Field(
        default_factory=list,
        description="Earlier plan steps run only to reach this case's preconditions. Not part of the verdict.",
    )
    expected_results: list[ExpectationCheck] = Field(default_factory=list)
    page_events: list[str] = Field(default_factory=list)
    screenshots: list[str] = Field(default_factory=list)
    usage: dict[str, Any] = Field(default_factory=dict)
    artifacts_dir: str | None = None
    locators_file: str | None = None
    plan_fingerprint: str | None = Field(None, description="Fingerprint of the test case as executed (see test_plan.fingerprint).")
    error: str | None = None
    generated_script_path: str | None = None


# ---------------------------------------------------------------------------
# Generated Playwright scripts
# ---------------------------------------------------------------------------

GENERATOR_VERSION = "1.22"


class GenerationStatus(str, Enum):
    GENERATED = "generated"
    UNCHANGED = "unchanged"
    SKIPPED = "skipped"
    REJECTED = "rejected"


class AssertionSource(str, Enum):
    EXPECTED_RESULT = "expected_result"
    PLAN_ASSERTION = "plan_assertion"
    ACTION_STATE = "action_state"
    NAVIGATION = "navigation"
    DIALOG = "dialog"


class ExpectedResultCoverage(BaseModel):
    step_id: str | None = Field(None, description="None for test-case-level expected results.")
    expected: str
    assertions: list[str] = Field(default_factory=list)
    note: str | None = Field(
        None,
        description="Optional classifier note, e.g. ai_judged when Playwright cannot assert the clause.",
    )


class ScriptRunStatus(str, Enum):
    """Outcome of executing a generated script with the Playwright execution engine."""

    PASSED = "PASSED"    # every step and assertion passed
    FAILED = "FAILED"    # an assertion (derived from the plan's expected results) failed
    BLOCKED = "BLOCKED"  # not executed: no approved script, script modified or stale, test data missing, app unreachable
    ERROR = "ERROR"      # executed but could not complete: element not found, timeout, crash, no results


class ScriptApproval(BaseModel):
    approved_by: str
    approved_at: datetime
    note: str | None = None


class ScriptExecutionRecord(BaseModel):
    run_id: str
    status: ScriptRunStatus
    executed_at: datetime
    duration_ms: int = 0
    report: str | None = None


class RecoveryLink(BaseModel):
    """Why a script version was created by the recovery engine."""

    recovery_id: str
    replaces_version: int
    failed_run_id: str
    failed_step_id: str | None = None
    classification: FailureClassification


class ScriptVersion(BaseModel):
    version: int
    file: str
    generated_at: datetime
    generator_version: str = GENERATOR_VERSION
    content_sha256: str
    file_sha256: str | None = Field(None, description="Hash of the whole file as written; detects edits after generation.")
    source_run_id: str
    source_execution: str
    confirmed_by_runs: list[str] = Field(default_factory=list)
    plan_source: str | None = None
    plan_fingerprint: str | None = None
    assertion_counts: dict[str, int] = Field(default_factory=dict)
    expected_results: list[ExpectedResultCoverage] = Field(default_factory=list)
    review_required: bool = False
    warnings: list[str] = Field(default_factory=list)
    approval: ScriptApproval | None = None
    first_execution: ScriptExecutionRecord | None = Field(
        None, description="The initial execution: whether the script reproduced the passed AI execution on its own."
    )
    last_execution: ScriptExecutionRecord | None = None
    recovery: RecoveryLink | None = None
    withdrawn: str | None = Field(None, description="Why the version must not be executed (e.g. a correction that failed validation).")

    def is_approved(self, auto_approve: bool = True) -> bool:
        """Explicitly approved, or (with auto-approval) generated with nothing left for review."""
        return self.approval is not None or (auto_approve and not self.review_required)


class ScriptManifest(BaseModel):
    """`manifest.json` next to a test case's scripts: every version, newest last."""

    plan_id: str
    test_case_id: str
    test_case_name: str
    latest_version: int = Field(0, description="Highest version number ever written.")
    versions: list[ScriptVersion] = Field(default_factory=list)

    @property
    def latest(self) -> ScriptVersion | None:
        """The newest version that has not been withdrawn: the one that is executed."""
        return next((v for v in reversed(self.versions) if not v.withdrawn), None)


class GenerationResult(BaseModel):
    plan_id: str
    test_case_id: str
    status: GenerationStatus
    reason: str | None = None
    script_path: str | None = None
    version: int | None = None
    review_required: bool = False
    warnings: list[str] = Field(default_factory=list)
    assertion_counts: dict[str, int] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Playwright execution of generated scripts (report)
# ---------------------------------------------------------------------------

class ScriptStepStatus(str, Enum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    ERROR = "ERROR"
    NOT_RUN = "NOT_RUN"


class AssertionFailure(BaseModel):
    step_id: str
    expected_results: list[str] = Field(default_factory=list, description="The step's expected results as written in the plan.")
    message: str = Field(description="The failed assertion's message: the expected result it checks.")
    details: str | None = Field(None, description="Playwright's explanation: locator, expected and received values, call log.")


class ScriptStepResult(BaseModel):
    step_id: str
    description: str
    expected_results: list[str] = Field(default_factory=list)
    status: ScriptStepStatus
    actual_result: str
    started_at: datetime | None = None
    duration_ms: int = 0
    url_after: str | None = None
    error: str | None = None
    screenshot: str | None = None
    browser_log: list[str] = Field(default_factory=list)
    dom_snapshot: str | None = Field(None, description="Page state at the failure: URL, title, ARIA snapshot, interactive elements.")
    ai_status: str | None = Field(None, description="Status of the same step in the AI execution the script came from.")
    ai_actual_result: str | None = None
    ai_duration_ms: int | None = None
    reproduced: bool | None = Field(None, description="The step passed as it did in the AI execution (None: not run).")


class ReproductionCheck(BaseModel):
    source_run_id: str | None = None
    source_execution: str | None = None
    ai_status: str | None = None
    ai_duration_ms: int | None = None
    reproduced: bool | None = Field(None, description="None when the script was not executed (BLOCKED).")
    summary: str


class ScriptCaseResult(BaseModel):
    run_id: str
    plan_id: str
    test_case_id: str
    test_case_name: str
    status: ScriptRunStatus
    reason: str | None = Field(None, description="Why the status is not PASSED.")
    script: str | None = None
    script_version: int | None = None
    generator_version: str | None = None
    script_sha256: str | None = None
    initial_execution: bool = Field(False, description="First execution of this script version.")
    reproduction: ReproductionCheck
    started_at: datetime
    finished_at: datetime | None = None
    duration_ms: int = Field(0, description="Wall-clock time including the test runner start-up.")
    script_duration_ms: int | None = Field(None, description="Time measured by the script itself (browser start to finish).")
    app_url: str | None = None
    browser: str | None = None
    headless: bool | None = None
    command: list[str] = Field(default_factory=list)
    exit_code: int | None = None
    preconditions: list[str] = Field(default_factory=list, description="Not automated; assumed to hold.")
    steps: list[ScriptStepResult] = Field(default_factory=list)
    assertion_failures: list[AssertionFailure] = Field(default_factory=list)
    screenshots: list[str] = Field(default_factory=list)
    trace: str | None = None
    artifacts_dir: str | None = None
    log_file: str | None = None
    result_file: str | None = None
    junit_file: str | None = None
    warnings: list[str] = Field(default_factory=list)


class ScriptRunSummary(BaseModel):
    total: int = 0
    passed: int = 0
    failed: int = 0
    blocked: int = 0
    error: int = 0
    reproduced: int = 0
    not_reproduced: int = 0
    not_verified: int = 0


class ScriptRunReport(BaseModel):
    report_type: str = "playwright_execution"
    run_id: str
    plan_id: str
    plan_name: str
    plan_source: str | None = None
    started_at: datetime
    finished_at: datetime | None = None
    duration_ms: int = 0
    environment: dict[str, Any] = Field(default_factory=dict)
    summary: ScriptRunSummary = Field(default_factory=ScriptRunSummary)
    results: list[ScriptCaseResult] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Failure analysis and self-healing (recovery report)
# ---------------------------------------------------------------------------

MAX_RECOVERY_ATTEMPTS = 10


class RecoveryStatus(str, Enum):
    RECOVERED = "RECOVERED"        # a corrected script passed and validated every original expected result
    FAILED = "FAILED"              # the application does not meet the expected result (confirmed defect)
    NEEDS_REVIEW = "NEEDS_REVIEW"  # no validated correction; a person has to look at it


class OriginalFailure(BaseModel):
    run_id: str
    status: ScriptRunStatus
    reason: str | None = None
    step_id: str | None = None
    step_description: str | None = None
    expected_results: list[str] = Field(default_factory=list, description="The failed step's expected results from the plan.")
    error: str | None = None
    assertion: AssertionFailure | None = None
    screenshot: str | None = None
    dom_snapshot: str | None = None
    script: str | None = None
    script_version: int | None = None
    log_file: str | None = None
    preserved_dir: str | None = Field(None, description="Copy of the failed execution's logs and artifacts.")


class AgentInvestigation(BaseModel):
    """Re-execution of the test case by the AI browser agent, focused on the failed step."""

    run_id: str
    status: str
    execution: str | None = None
    failed_step_id: str | None = None
    focus_step_status: str | None = None
    focus_step_actual_result: str | None = None
    expected_result_met: bool | None = None
    error: str | None = None
    duration_ms: int = 0


class LocatorChange(BaseModel):
    step_id: str
    before: list[str] = Field(default_factory=list)
    after: list[str] = Field(default_factory=list)


class ScriptCorrection(BaseModel):
    generation_status: str
    reason: str | None = None
    previous_version: int | None = None
    new_version: int | None = None
    script: str | None = None
    changed_steps: list[str] = Field(default_factory=list)
    locator_changes: list[LocatorChange] = Field(default_factory=list)
    diff: str | None = Field(None, description="Unified diff of the step code, previous version -> new version.")
    diff_file: str | None = None


class RecoveryAttempt(BaseModel):
    attempt: int
    started_at: datetime
    finished_at: datetime | None = None
    duration_ms: int = 0
    failure_run_id: str
    failure_step_id: str | None = None
    failure_reason: str | None = None
    signals: list[str] = Field(default_factory=list, description="Deterministic hints from the error and page state.")
    analysis: FailureAnalysis | None = None
    analysis_error: str | None = None
    analysis_usage: dict[str, Any] = Field(default_factory=dict)
    investigation: AgentInvestigation | None = None
    classification: FailureClassification = FailureClassification.UNKNOWN
    decision: str = ""
    correction: ScriptCorrection | None = None
    execution: ScriptCaseResult | None = Field(None, description="Re-execution of the updated script.")
    artifacts_dir: str | None = None


class CaseRecovery(BaseModel):
    recovery_id: str
    plan_id: str
    test_case_id: str
    test_case_name: str
    original_failure: OriginalFailure
    classification: FailureClassification
    ai_analysis: FailureAnalysis | None = None
    suggested_correction: str | None = None
    updated_script: ScriptCorrection | None = None
    attempts: list[RecoveryAttempt] = Field(default_factory=list)
    final_status: RecoveryStatus
    final_reason: str
    final_execution: ScriptCaseResult | None = None
    expected_results_validated: list[str] = Field(default_factory=list)
    started_at: datetime
    finished_at: datetime | None = None
    duration_ms: int = 0


class RecoverySummary(BaseModel):
    total: int = 0
    recovered: int = 0
    failed: int = 0
    needs_review: int = 0


class RecoveryReport(BaseModel):
    report_type: str = "recovery"
    recovery_id: str
    plan_id: str
    plan_name: str
    source_report: str | None = Field(None, description="The Playwright execution report whose failures were recovered.")
    llm: str
    max_attempts: int
    started_at: datetime
    finished_at: datetime | None = None
    duration_ms: int = 0
    summary: RecoverySummary = Field(default_factory=RecoverySummary)
    results: list[CaseRecovery] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# End-to-end regression run (main execution controller)
# ---------------------------------------------------------------------------

class PipelineStage(str, Enum):
    PLAN_READING = "plan_reading"
    PLAN_VALIDATION = "plan_validation"
    AI_EXECUTION = "ai_execution"
    DOM_CAPTURE = "dom_capture"
    LOCATOR_IDENTIFICATION = "locator_identification"
    SCRIPT_GENERATION = "script_generation"
    SCRIPT_VALIDATION = "script_validation"
    PLAYWRIGHT_EXECUTION = "playwright_execution"
    FAILURE_CLASSIFICATION = "failure_classification"
    AI_RECOVERY = "ai_recovery"
    FINAL_RESULT = "final_result"


CASE_STAGES = [
    PipelineStage.AI_EXECUTION, PipelineStage.DOM_CAPTURE, PipelineStage.LOCATOR_IDENTIFICATION,
    PipelineStage.SCRIPT_GENERATION, PipelineStage.SCRIPT_VALIDATION, PipelineStage.PLAYWRIGHT_EXECUTION,
    PipelineStage.FAILURE_CLASSIFICATION, PipelineStage.AI_RECOVERY, PipelineStage.FINAL_RESULT,
]


class StageStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"  # the stage did its work (its outcome may still be a failed test)
    FAILED = "FAILED"        # the stage's outcome stops the test case from going further as planned
    SKIPPED = "SKIPPED"      # not applicable (e.g. no recovery for a passed script)
    ERROR = "ERROR"          # an unexpected error inside the stage


class StageRecord(BaseModel):
    stage: PipelineStage
    status: StageStatus = StageStatus.PENDING
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int = 0
    summary: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[str] = Field(default_factory=list)
    error: str | None = None


class CaseStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    PASSED = "PASSED"              # the generated script passed and validated every expected result
    RECOVERED = "RECOVERED"        # the script failed for an automation reason and a validated corrected version passed
    FAILED = "FAILED"              # an expected result is not met (AI execution, or script failure confirmed as a defect)
    NEEDS_REVIEW = "NEEDS_REVIEW"  # no trustworthy verdict: no script, unconfirmed cause, unvalidated correction
    BLOCKED = "BLOCKED"            # could not run: invalid plan, script awaiting approval, test data missing, app unreachable
    ERROR = "ERROR"                # the execution could not complete (agent error, script error without recovery, crash)


FINAL_CASE_STATUSES = {CaseStatus.PASSED, CaseStatus.RECOVERED, CaseStatus.FAILED, CaseStatus.NEEDS_REVIEW,
                       CaseStatus.BLOCKED, CaseStatus.ERROR}


class ExpectedResultOutcome(BaseModel):
    """One expected result of the plan with what was actually observed in the AI execution."""

    step_id: str = Field(description="The step, or 'EXPECTED' for a test-case-level expected result.")
    expected: str
    actual: str | None = None
    met: bool | None = None
    duration_ms: int | None = Field(None, description="Duration of the step (e.g. the response time of a prompt).")


class CaseRun(BaseModel):
    plan_id: str
    test_case_id: str
    test_case_name: str
    status: CaseStatus = CaseStatus.PENDING
    reason: str | None = None
    previous_status: CaseStatus | None = Field(None, description="Status of the test case in the previous run (history).")
    current_stage: PipelineStage | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int = 0
    stages: list[StageRecord] = Field(default_factory=list)
    ai_run_id: str | None = None
    ai_status: str | None = None
    ai_execution: str | None = Field(None, description="execution.json of the AI browser execution.")
    expected_results: list[ExpectedResultOutcome] = Field(default_factory=list)
    locators_file: str | None = None
    script: str | None = None
    script_version: int | None = None
    playwright_status: ScriptRunStatus | None = None
    playwright_reason: str | None = None
    playwright_artifacts: str | None = None
    failure_classification: FailureClassification | None = None
    failure_classified_by: str | None = Field(None, description="'ai_recovery' (confirmed) or 'rules' (suspected only).")
    recovery_status: RecoveryStatus | None = None
    recovered_script_version: int | None = None
    error_log: str | None = Field(None, description="Traceback of an unexpected error, if any.")

    def stage(self, stage: PipelineStage) -> StageRecord | None:
        return next((s for s in self.stages if s.stage == stage), None)


class PlanRun(BaseModel):
    source: str
    plan_id: str | None = None
    plan_name: str | None = None
    source_sha256: str | None = Field(None, description="Hash of the plan file when it was read.")
    preserved_copy: str | None = Field(None, description="Byte-for-byte copy of the plan file as executed.")
    plan_unchanged: bool | None = Field(None, description="The plan file still has the same hash after the run.")
    stages: list[StageRecord] = Field(default_factory=list)
    validation_issues: list[ValidationIssue] = Field(default_factory=list)
    cases: list[CaseRun] = Field(default_factory=list)
    playwright_report: str | None = None
    recovery_report: str | None = None
    error: str | None = None


class RegressionSummary(BaseModel):
    plans: int = 0
    total: int = 0
    passed: int = 0
    recovered: int = 0
    failed: int = 0
    needs_review: int = 0
    blocked: int = 0
    error: int = 0


class ScriptPreservation(BaseModel):
    checked: int = Field(0, description="Script version files that existed before the run.")
    preserved: bool = True
    problems: list[str] = Field(default_factory=list)


class RegressionReport(BaseModel):
    report_type: str = "regression"
    run_id: str
    started_at: datetime
    finished_at: datetime | None = None
    duration_ms: int = 0
    finished: bool = Field(False, description="False while the run is in progress (status.json).")
    llm: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)
    environment: dict[str, Any] = Field(default_factory=dict)
    summary: RegressionSummary = Field(default_factory=RegressionSummary)
    plans: list[PlanRun] = Field(default_factory=list)
    script_versions: ScriptPreservation = Field(default_factory=ScriptPreservation)
    history_file: str | None = None
    status_file: str | None = None
    excel_file: str | None = Field(None, description="Excel result sheet, updated after every test case.")
    warnings: list[str] = Field(default_factory=list)


class HistoryEntry(BaseModel):
    """One line of the execution history (`output/history/executions.jsonl`)."""

    run_id: str
    recorded_at: datetime
    plan_id: str
    plan_source: str | None = None
    test_case_id: str
    test_case_name: str
    status: CaseStatus
    reason: str | None = None
    previous_status: CaseStatus | None = None
    duration_ms: int = 0
    ai_status: str | None = None
    playwright_status: ScriptRunStatus | None = None
    script_version: int | None = None
    recovery_status: RecoveryStatus | None = None
    failure_classification: FailureClassification | None = None
    report: str | None = None
