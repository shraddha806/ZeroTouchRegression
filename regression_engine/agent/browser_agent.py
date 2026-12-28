"""AI browser agent.

Executes one approved test case in a real browser:

1. A controlled browser session is launched (Playwright, fresh profile) and
   navigated to the application URL.
2. A Browser Use agent attaches to that tab, restricted to the application's
   domain, with the test case outline and execution rules as its system
   instructions.
3. Each test step is sent to the agent as its own task with its own time
   and action budget. The agent keeps the conversation from earlier steps
   but performs only the current one, then returns a structured
   `StepReport` (actions, elements, actual result, verdict).
4. Structured navigate steps are executed directly by Playwright; URL and
   text assertions are cross-checked by Playwright after the agent.
5. After every step the engine waits for the page to settle, records URL,
   title, browser events and a screenshot, and saves the execution record.
6. In parallel, an in-page recorder observes which elements the agent
   interacted with; after every step their locators are built, verified
   and stored in `locators.json` with a DOM snapshot (see
   `regression_engine.locators.manager`).
7. Case-level expected results are verified once all steps have passed.

A failed step stops the test case (remaining steps are marked skipped)
unless ZTR_CONTINUE_ON_FAILURE is set; infrastructure errors always stop it.
"""

import asyncio
import json
import logging
import os
import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

os.environ.setdefault("ANONYMIZED_TELEMETRY", "false")

from browser_use import Agent, Browser  # noqa: E402
from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart, UserPromptPart  # noqa: E402

from regression_engine.agent.browser_session import BrowserSessionError, ControlledBrowserSession  # noqa: E402
from regression_engine.agent.mfa import complete_terminal_verification, verification_required  # noqa: E402
from regression_engine.agent.prompts import StepReport, step_task, system_extension, verification_task  # noqa: E402
from regression_engine.agent.salesforce_form import (  # noqa: E402
    QUOTE_NAME,
    finish_salesforce_step,
    lead_values,
    open_awaited_quote,
)
from regression_engine.agent.recorder import ExecutionRecorder  # noqa: E402
from regression_engine.config import Settings  # noqa: E402
from regression_engine.locators.manager import LocatorManager  # noqa: E402
from regression_engine.models import (  # noqa: E402
    ActionRecord,
    ActionType,
    AgentCell,
    ElementRef,
    ExecutedBy,
    ExpectationCheck,
    LocatorMap,
    Status,
    StepResult,
    TestCase,
    TestCaseResult,
    TestPlan,
)
from regression_engine.redaction import Redactor  # noqa: E402
from regression_engine.test_plan.agent_task import (  # noqa: E402
    ATTACHMENT_FILE,
    AgentStepInstruction,
    AgentTask,
    build_agent_task,
)
from regression_engine.test_plan.fingerprint import case_fingerprint  # noqa: E402
from regression_engine.test_plan.setup import setup_steps  # noqa: E402
from regression_engine.utils import safe_name, utc_now  # noqa: E402

logger = logging.getLogger(__name__)

HARD_TIMEOUT_GRACE_S = 60
MIN_STEP_BUDGET_S = 5
CLEANUP_TIMEOUT_S = 30
MAX_CELL_OUTPUT = 8000


@dataclass
class AgentOutcome:
    report: StepReport | None = None
    agent_status: str = "error"
    success: bool | None = None
    turns: int = 0
    cells: list[AgentCell] = field(default_factory=list)
    error: str | None = None


class AIBrowserAgent:
    def __init__(
        self,
        settings: Settings,
        llm: Any,
        run_id: str,
        on_step_update: Callable[[TestCaseResult, StepResult], None] | None = None,
    ) -> None:
        self.settings = settings
        self.llm = llm
        self.run_id = run_id
        self.on_step_update = on_step_update
        self.profile_dir = None

    async def execute(self, plan: TestPlan, case: TestCase, investigation: str | None = None) -> TestCaseResult:
        """Execute one test case and return its execution record (also saved as execution.json).

        `investigation` is a brief from the recovery engine about a failed script, added to the agent's instructions.
        """
        task = build_agent_task(plan, case)
        result = TestCaseResult(
            run_id=self.run_id,
            plan_id=plan.plan_id,
            test_case_id=case.id,
            name=case.name or case.id,
            application_url=task.start_url,
            plan_fingerprint=case_fingerprint(plan, case),
            started_at=utc_now(),
            step_results=[
                StepResult(
                    step_id=s.step_id,
                    order=s.order,
                    description=s.instruction,
                    action=s.action.value if s.action else None,
                    expected_result=s.expected_result,
                )
                for s in task.steps
            ],
            setup_step_results=[
                StepResult(
                    step_id=s.step_id,
                    order=index,
                    description=s.instruction,
                    action=s.action.value if s.action else None,
                    expected_result=s.expected_result,
                )
                for index, s in enumerate(task.setup_steps, 1)
            ],
        )
        notify = (lambda step: self.on_step_update(result, step)) if self.on_step_update else None
        case_dir = self.settings.runs_dir / self.run_id / safe_name(case.id)
        redactor = Redactor(task.sensitive_data_for_agent())
        recorder = ExecutionRecorder(result, case_dir, redactor, notify)
        execution = _CaseExecution(self.settings, self.llm, task, recorder, profile_dir=self.profile_dir)
        execution.investigation = investigation
        execution.locators = LocatorManager(
            case_dir,
            LocatorMap(
                run_id=self.run_id,
                plan_id=plan.plan_id,
                test_case_id=case.id,
                test_case_name=case.name or case.id,
                application_url=task.start_url,
            ),
            {s.id: s for s in case.steps} | {setup_id: step for setup_id, _other, step in setup_steps(plan, case)},
            redactor,
            execution.dialog_open,
            snapshots=self.settings.dom_snapshots,
            max_elements=self.settings.dom_max_elements,
        )
        await execution.run()
        return result


class _CaseExecution:
    def __init__(
        self,
        settings: Settings,
        llm: Any,
        task: AgentTask,
        recorder: ExecutionRecorder,
        profile_dir=None,
    ) -> None:
        self.settings = settings
        self.llm = llm
        self.task = task
        self.recorder = recorder
        self.profile_dir = profile_dir
        self.result = recorder.result
        self.locators: LocatorManager | None = None
        self.investigation: str | None = None
        self.session: ControlledBrowserSession | None = None
        self.browser: Browser | None = None
        self.agent: Agent | None = None
        self.agent_unusable: str | None = None
        self.message_count = 0
        self.usage: dict[str, Any] = {"input_tokens": 0, "output_tokens": 0, "requests": 0, "cost_usd": 0.0}

    # ------------------------------------------------------------------
    # Test case
    # ------------------------------------------------------------------

    async def run(self) -> None:
        self.recorder.start_case()
        self._copy_attachment_fixture()
        deadline = time.monotonic() + self.settings.test_case_timeout_s
        error: str | None = None
        skip_reason = "Not executed."
        try:
            async with ControlledBrowserSession(self.settings, profile_dir=self.profile_dir) as session:
                self.session = session
                self.result.browser = {
                    "engine": "chromium",
                    "channel": self.settings.browser_channel or "playwright-chromium",
                    "headless": self.settings.headless,
                    "viewport": f"{self.settings.viewport_width}x{self.settings.viewport_height}",
                    "llm": f"{self.settings.llm_provider.value}:{self.settings.llm_model}",
                }
                if self.locators:
                    await self.locators.install(session.context)
                    self.result.locators_file = self.recorder.relative(self.locators.path)
                try:
                    error, skip_reason = await self._run_steps(deadline)
                finally:
                    await self._close_agent()
                    self.result.page_events += session.drain_events()
        except BrowserSessionError as exc:
            error = skip_reason = str(exc)
        except Exception as exc:
            logger.exception("Test case %s crashed", self.result.test_case_id)
            error = skip_reason = f"Internal error: {type(exc).__name__}: {exc}"
        except asyncio.CancelledError:
            for step in [*self.result.setup_step_results, *self.result.step_results]:
                if step.status == Status.RUNNING:
                    self.recorder.finish_step(step, Status.ERROR, "Execution was interrupted.")
            self.recorder.skip_remaining("Execution was interrupted.")
            self.recorder.finish_case("Execution was interrupted.")
            raise
        self.result.usage = self.usage
        self.recorder.skip_remaining(skip_reason)
        self.recorder.finish_case(error)

    async def _run_steps(self, deadline: float) -> tuple[str | None, str]:
        session = self.session
        page = await session.first_page()
        nav_error = await session.navigate(page, self.task.start_url)
        self.result.page_events += session.drain_events()
        shot = self.recorder.screenshot_path("00_start")
        if not await session.screenshot(page, shot):
            self.result.screenshots.append(self.recorder.relative(shot))
        if nav_error:
            return nav_error, f"Application could not be opened: {nav_error}"
        if self.locators:
            self.locators.discard_pending()

        for instruction, step in zip(self.task.setup_steps, self.result.setup_step_results):
            budget = deadline - time.monotonic()
            if budget < MIN_STEP_BUDGET_S:
                message = f"Test case time limit of {self.settings.test_case_timeout_s}s reached during precondition setup."
                return message, message
            await self._execute_step(instruction, step, budget, setup=True)
            if self.agent_unusable:
                return self.agent_unusable, f"Skipped: {self.agent_unusable}"
            if step.status != Status.PASSED:
                return None, (f"Skipped because precondition setup {step.step_id} did not reach the state "
                              "this test case requires.")

        for instruction, step in zip(self.task.steps, self.result.step_results):
            budget = deadline - time.monotonic()
            if budget < MIN_STEP_BUDGET_S:
                message = f"Test case time limit of {self.settings.test_case_timeout_s}s reached."
                return message, message
            await self._execute_step(instruction, step, budget)
            if self.agent_unusable:
                return self.agent_unusable, f"Skipped: {self.agent_unusable}"
            if step.status == Status.ERROR:
                return None, f"Skipped because step {step.step_id} could not be executed."
            if step.status == Status.FAILED and not self._continues_after_failure(instruction):
                return None, f"Skipped because step {step.step_id} failed."

        if self.task.expected_results:
            await self._verify_case_expectations(deadline)
        return None, "Not executed."

    # ------------------------------------------------------------------
    # Steps
    # ------------------------------------------------------------------

    async def _execute_step(self, instruction: AgentStepInstruction, step: StepResult, budget: float,
                            setup: bool = False) -> None:
        session = self.session
        self.recorder.start_step(step)
        step.url_before, _ = await session.page_state(await self._current_page())
        timeout = min(self.settings.step_timeout_s, budget)

        status, error = Status.ERROR, None
        try:
            if instruction.action == ActionType.NAVIGATE and instruction.navigate_url:
                status, error = await self._navigate_step(instruction, step, timeout)
            else:
                step.executed_by = ExecutedBy.AGENT
                await self._open_awaited_quote(instruction, step)
                outcome = await self._run_agent(
                    step_task(
                        instruction,
                        len(self.task.steps),
                        setup=setup,
                        test_data=self.task.test_data_notes,
                    ),
                    timeout,
                )
                status, error = self._apply_outcome(step, outcome, instruction.expected_result)
                status, error = await self._finish_verification(
                    instruction, step, status, error, timeout, setup
                )
                status, error = await self._finish_salesforce(instruction, step, status, error)
                if status == Status.PASSED:
                    status, error = await self._engine_checks(instruction, step)
        except Exception as exc:
            logger.exception("Step %s crashed", step.step_id)
            status, error = Status.ERROR, f"Internal error while executing the step: {type(exc).__name__}: {exc}"

        await self._capture_after_step(step, failed=status in (Status.FAILED, Status.ERROR))
        await self._capture_locators(step)
        self.recorder.finish_step(step, status, error)
        if self.locators:
            self.locators.update_status(step)

    async def _navigate_step(
        self, instruction: AgentStepInstruction, step: StepResult, timeout: float
    ) -> tuple[Status, str | None]:
        step.executed_by = ExecutedBy.ENGINE
        page = await self._current_page()
        nav_error = await self.session.navigate(page, instruction.navigate_url)
        url, title = await self.session.page_state(page)
        step.actions.append(
            ActionRecord(
                sequence=1,
                action="navigate",
                target=instruction.navigate_url,
                outcome=nav_error or f"loaded {url} ({title or 'untitled'})",
                executed_by=ExecutedBy.ENGINE,
            )
        )
        if nav_error:
            step.actual_result = nav_error
            return Status.FAILED, nav_error
        step.actual_result = f"Page loaded: {title or 'untitled'} ({url})"
        if not instruction.expected_result:
            return Status.PASSED, None

        step.executed_by = ExecutedBy.AGENT
        context = f"Step {instruction.order} [{instruction.step_id}] navigated to {instruction.navigate_url}."
        outcome = await self._run_agent(verification_task([instruction.expected_result], context), timeout)
        return self._apply_outcome(step, outcome, instruction.expected_result)

    async def _finish_verification(
        self,
        instruction: AgentStepInstruction,
        step: StepResult,
        status: Status,
        error: str | None,
        timeout: float,
        setup: bool,
    ) -> tuple[Status, str | None]:
        """If login stopped on a verification page, collect the code from the terminal and continue."""
        page = await self._current_page()
        if not await verification_required(page, self.session):
            return status, error
        result = await complete_terminal_verification(page, self.session)
        step.actions.append(
            ActionRecord(
                sequence=len(step.actions) + 1,
                action="fill",
                target="Verification Code",
                value="<entered in terminal>",
                outcome="Verification code accepted." if result.completed else result.error,
                executed_by=ExecutedBy.ENGINE,
            )
        )
        if not result.completed:
            step.actual_result = result.error
            return Status.FAILED, result.error
        if _login_step(instruction):
            page = await self._current_page()
            url, title = await self.session.page_state(page)
            if await verification_required(page, self.session) or "login | salesforce" in (title or "").lower():
                reason = "Verification finished, but the application login page is still showing."
                step.actual_result = reason
                return Status.FAILED, reason
            step.actual_result = f"Login completed after the verification code was entered in the terminal. Page: {title or 'untitled'} ({url})."
            if instruction.expected_result:
                step.checks.append(
                    ExpectationCheck(
                        expected=instruction.expected_result,
                        actual=step.actual_result,
                        met=True,
                        method="engine",
                    )
                )
            return Status.PASSED, None
        outcome = await self._run_agent(
            step_task(
                instruction,
                len(self.task.steps),
                setup=setup,
                test_data=self.task.test_data_notes,
            ),
            timeout,
        )
        return self._apply_outcome(step, outcome, instruction.expected_result)

    async def _open_awaited_quote(self, instruction: AgentStepInstruction, step: StepResult) -> None:
        """Open the Quote saved by an earlier step when this step waits for its page."""
        name = None
        for earlier in [*self.task.setup_steps, *self.task.steps]:
            if earlier is instruction:
                break
            found = QUOTE_NAME.findall(earlier.instruction or "")
            name = found[-1] if found else name
        action = await open_awaited_quote(await self._current_page(), self.session, instruction.instruction, name)
        if action:
            step.actions.append(
                ActionRecord(
                    sequence=len(step.actions) + 1,
                    action=action.action,
                    target=action.target,
                    outcome=action.outcome,
                    executed_by=ExecutedBy.ENGINE,
                )
            )

    def _entered_lead(self, instruction: AgentStepInstruction) -> dict[str, str]:
        """Fields of the Lead most recently entered, up to and including this step."""
        entered = {}
        for step in [*self.task.setup_steps, *self.task.steps]:
            entered = lead_values(step.instruction) or entered
            if step is instruction:
                break
        return entered

    async def _finish_salesforce(
        self,
        instruction: AgentStepInstruction,
        step: StepResult,
        status: Status,
        error: str | None,
    ) -> tuple[Status, str | None]:
        """Complete named Salesforce Lightning fields and Save when the agent left the form unfinished."""
        page = await self._current_page()
        result = await finish_salesforce_step(
            page, self.session, instruction, self.task.test_data_notes, agent_passed=status == Status.PASSED,
            lead=self._entered_lead(instruction),
        )
        for action in result.actions:
            step.actions.append(
                ActionRecord(
                    sequence=len(step.actions) + 1,
                    action=action.action,
                    target=action.target,
                    value=action.value,
                    outcome=action.outcome,
                    executed_by=ExecutedBy.ENGINE,
                )
            )
        if result.actions:
            step.executed_by = ExecutedBy.ENGINE if step.executed_by == ExecutedBy.ENGINE else step.executed_by
        if not result.required:
            return status, error
        if result.completed and status != Status.PASSED and not result.proven:
            return status, error  # nothing on the page contradicts the agent's report
        if result.completed:
            step.actual_result = result.actual or step.actual_result
            if instruction.expected_result:
                step.checks.append(
                    ExpectationCheck(
                        expected=instruction.expected_result,
                        actual=step.actual_result or "",
                        met=True,
                        method="engine",
                    )
                )
            return Status.PASSED, None
        if status == Status.PASSED or result.actions:
            reason = result.error or "The Salesforce form was not saved with the expected result."
            step.actual_result = result.actual or step.actual_result
            return Status.FAILED, reason
        return status, error

    async def _engine_checks(self, instruction: AgentStepInstruction, step: StepResult) -> tuple[Status, str | None]:
        """Cross-check URL and text assertions with Playwright after the agent reported success."""
        value = instruction.value
        if not value or "<secret:" in value or instruction.action not in (ActionType.ASSERT_URL, ActionType.ASSERT_TEXT):
            return Status.PASSED, None
        page = await self._current_page()
        await self.session.settle(page)
        if instruction.action == ActionType.ASSERT_URL:
            url = page.url if page else ""
            expected_url = urljoin(self.task.start_url, value)
            met = value in url or url.rstrip("/") == expected_url.rstrip("/")
            check = ExpectationCheck(expected=f"URL matches {value}", actual=url, met=met, method="url_check")
        else:
            text = await self.session.page_text(page) if page else None
            met = text is not None and value.casefold() in text.casefold()
            actual = "text found on page" if met else "text not found on page"
            check = ExpectationCheck(expected=f"Page shows text '{value}'", actual=actual, met=met, method="text_check")
        step.checks.append(check)
        if not met:
            return Status.FAILED, f"Playwright check failed: {check.expected}; actual: {check.actual}"
        return Status.PASSED, None

    def _apply_outcome(
        self, step: StepResult, outcome: AgentOutcome, expected_result: str | None
    ) -> tuple[Status, str | None]:
        step.agent_status = outcome.agent_status
        step.agent_turns += outcome.turns
        step.agent_cells += outcome.cells
        report = outcome.report
        if report is None:
            return Status.ERROR, outcome.error or f"The agent returned no step report (status: {outcome.agent_status})."

        offset = len(step.actions)
        step.actions += [
            ActionRecord(sequence=offset + i + 1, **a.model_dump()) for i, a in enumerate(report.actions_performed)
        ]
        step.elements += [ElementRef(**e.model_dump()) for e in report.elements_used]
        step.actual_result = report.actual_result
        if report.checks:
            step.checks += [ExpectationCheck(**c.model_dump(), method="agent") for c in report.checks]
        elif expected_result:
            step.checks.append(
                ExpectationCheck(
                    expected=expected_result, actual=report.actual_result, met=report.expected_result_met, method="agent"
                )
            )

        if report.status != "passed":
            label = "could not be performed" if report.status == "blocked" else "did not produce the expected result"
            return Status.FAILED, report.failure_reason or f"The step {label}."
        if report.expected_result_met is False or any(c.met is False for c in report.checks):
            return Status.FAILED, report.failure_reason or "The expected result was not observed."
        if outcome.success is False:
            return Status.FAILED, report.failure_reason or "The agent reported the step as unsuccessful."
        return Status.PASSED, None

    async def _capture_after_step(self, step: StepResult, failed: bool) -> None:
        session = self.session
        page = await self._current_page()
        if page is not None:
            await session.settle(page)
        step.url_after, step.page_title = await session.page_state(page)
        name = f"{step.order:02d}_{safe_name(step.step_id)}"
        shots = [(self.recorder.screenshot_path(name), False)]
        if failed:
            shots.append((self.recorder.screenshot_path(f"{name}_failure_full"), True))
        for path, full in shots:
            problem = await session.screenshot(page, path, full_page=full)
            if problem:
                step.page_events.append(problem)
            else:
                step.screenshots.append(self.recorder.relative(path))
        step.page_events = session.drain_events() + step.page_events

    async def _capture_locators(self, step: StepResult) -> None:
        if not self.locators:
            return
        try:
            step.page_events += await self.locators.capture_step(step, await self._current_page())
        except Exception as exc:
            logger.exception("Locator capture failed for step %s", step.step_id)
            step.page_events.append(f"locator capture failed: {type(exc).__name__}: {exc}")

    async def dialog_open(self) -> bool:
        return bool(self.session) and await self.session.dialog_open()

    async def _verify_case_expectations(self, deadline: float) -> None:
        expected = self.task.expected_results
        if any(s.status != Status.PASSED for s in self.result.step_results):
            self.result.expected_results = [ExpectationCheck(expected=e, actual="not verified: a step did not pass") for e in expected]
            return
        budget = min(self.settings.step_timeout_s, deadline - time.monotonic())
        if budget < MIN_STEP_BUDGET_S:
            self.result.error = f"Test case time limit of {self.settings.test_case_timeout_s}s reached before verification."
            return
        outcome = await self._run_agent(verification_task(expected, "All steps of the test case have been executed."), budget)
        if outcome.report is None:
            self.result.expected_results = [ExpectationCheck(expected=e, actual="not verified") for e in expected]
            self.result.error = outcome.error or "The agent could not verify the expected results."
            return
        report = outcome.report
        checks = [ExpectationCheck(**c.model_dump(), method="agent") for c in report.checks]
        if not checks:
            met = report.status == "passed" and report.expected_result_met is not False
            checks = [ExpectationCheck(expected=e, actual=report.actual_result, met=met) for e in expected]
        self.result.expected_results = checks
        page = await self._current_page()
        shot = self.recorder.screenshot_path("99_expected_results")
        if not await self.session.screenshot(page, shot):
            self.result.screenshots.append(self.recorder.relative(shot))

    # ------------------------------------------------------------------
    # Browser Use agent
    # ------------------------------------------------------------------

    def _copy_attachment_fixture(self) -> None:
        if not ATTACHMENT_FILE.is_file():
            return
        workspace = self.recorder.case_dir / "agent_workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ATTACHMENT_FILE, workspace / ATTACHMENT_FILE.name)

    def _continues_after_failure(self, instruction: AgentStepInstruction) -> bool:
        text = " ".join(instruction.on_failure)
        if re.search(r"\bstop execution\b", text, re.IGNORECASE):
            return False
        if re.search(r"\bcontinue\b", text, re.IGNORECASE):
            return True
        return self.settings.continue_on_failure

    def _allowed_domains(self) -> list[str]:
        hosts: list[str] = []
        texts = [
            self.task.start_url,
            *[step.instruction for step in self.task.setup_steps],
            *[step.instruction for step in self.task.steps],
            *[step.expected_result or "" for step in self.task.setup_steps],
            *[step.expected_result or "" for step in self.task.steps],
        ]
        for text in texts:
            for host in re.findall(r"https?://([^/\s\"']+)", text or "", flags=re.IGNORECASE):
                host = host.lower().rstrip(".")
                for candidate in (host, host[4:] if host.startswith("www.") else f"www.{host}"):
                    if candidate and candidate not in hosts:
                        hosts.append(candidate)
                    for extra in _salesforce_hosts(candidate):
                        if extra not in hosts:
                            hosts.append(extra)
        for domain in self.settings.allowed_domains:
            if domain not in hosts:
                hosts.append(domain)
        return hosts

    async def _run_agent(self, task_text: str, timeout: float) -> AgentOutcome:
        if self.agent_unusable:
            return AgentOutcome(error=self.agent_unusable)
        try:
            if self.agent is None:
                self.browser = Browser(
                    cdp_url=self.session.cdp_url, keep_alive=True, allowed_domains=self._allowed_domains()
                )
                self.agent = Agent(
                    task_text,
                    self.llm,
                    browser=self.browser,
                    output_model_schema=StepReport,
                    sensitive_data=self.task.sensitive_data_for_agent() or None,
                    extend_system_message=system_extension(self.task, self.investigation),
                    reasoning=self.settings.llm_reasoning,
                    workspace=self.recorder.case_dir / "agent_workspace",
                    judge=False,
                )
            else:
                self.agent.add_new_task(task_text)
            history = await asyncio.wait_for(
                self.agent.run(max_steps=self.settings.max_agent_steps, timeout=timeout),
                timeout=timeout + HARD_TIMEOUT_GRACE_S,
            )
        except asyncio.TimeoutError:
            self.agent_unusable = f"The agent did not return within {timeout:.0f}s and was stopped."
            return AgentOutcome(agent_status="timeout", error=self.agent_unusable)
        except Exception as exc:
            self.agent_unusable = f"The AI agent could not run: {type(exc).__name__}: {exc}"
            return AgentOutcome(error=self.agent_unusable)

        messages = self._new_messages(history.messages, task_text)
        self._add_usage(history)
        outcome = AgentOutcome(
            agent_status=history.status,
            success=history.success,
            turns=history.steps,
            cells=_extract_cells(messages),
        )
        report = history.structured_output
        if isinstance(report, StepReport):
            outcome.report = report
        elif history.status == "max_steps":
            outcome.error = f"The step exceeded the agent action limit ({self.settings.max_agent_steps} turns)."
        elif history.status == "timeout":
            outcome.error = f"The step exceeded its time limit ({timeout:.0f}s)."
        else:
            outcome.error = history.error or f"The agent returned no step report (status: {history.status})."
        return outcome

    def _new_messages(self, messages: list, task_text: str) -> list:
        """Messages belonging to the latest task (history can be compacted, so match the task prompt)."""
        for index in range(len(messages) - 1, -1, -1):
            message = messages[index]
            if isinstance(message, ModelRequest) and any(
                isinstance(p, UserPromptPart) and isinstance(p.content, str) and task_text in p.content
                for p in message.parts
            ):
                self.message_count = len(messages)
                return messages[index:]
        new = messages[self.message_count:] if self.message_count <= len(messages) else messages
        self.message_count = len(messages)
        return new

    def _add_usage(self, history: Any) -> None:
        usage = history.usage or {}
        self.usage["input_tokens"] += usage.get("input", 0)
        self.usage["output_tokens"] += usage.get("output", 0)
        self.usage["requests"] += usage.get("requests", 0)
        if history.cost_usd is None or self.usage["cost_usd"] is None:
            self.usage["cost_usd"] = None
        else:
            self.usage["cost_usd"] = round(self.usage["cost_usd"] + history.cost_usd, 6)

    async def _current_page(self):
        return await self.session.active_page(await asyncio.to_thread(self._agent_target_id))

    def _agent_target_id(self) -> str | None:
        """The tab the Browser Use agent is attached to (private Browser Use API; falls back gracefully)."""
        if self.browser is None or not getattr(self.browser, "name", None):
            return None
        try:
            from browser_use.browser.browser import _daemon_request

            return _daemon_request(self.browser.name, {"meta": "current_tab"}, timeout=5).get("targetId")
        except Exception:
            return None

    async def _close_agent(self) -> None:
        for closer in (self.agent.close if self.agent else None, self.browser.stop if self.browser else None):
            if closer is None:
                continue
            try:
                await asyncio.wait_for(closer(), timeout=CLEANUP_TIMEOUT_S)
            except Exception as exc:
                logger.debug("Agent cleanup failed: %s", exc)
        self.agent = self.browser = None


def _login_step(instruction: AgentStepInstruction) -> bool:
    text = f"{instruction.instruction} {instruction.expected_result or ''}".lower()
    return "log in" in text or "login" in text


def _salesforce_hosts(host: str) -> list[str]:
    """Salesforce login can leave the org host for Lightning or the login service."""
    if not host.endswith(".my.salesforce.com"):
        return []
    org = host[: -len(".my.salesforce.com")]
    return [f"{org}.lightning.force.com", "login.salesforce.com", "*.salesforce.com", "*.force.com"]


def _extract_cells(messages: list) -> list[AgentCell]:
    outputs: dict[str, str] = {}
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, ToolReturnPart) and part.tool_name == "python":
                    content = part.content
                    if isinstance(content, list):
                        content = next((c for c in content if isinstance(c, str)), "")
                    outputs[part.tool_call_id] = str(content)[:MAX_CELL_OUTPUT]
    cells = []
    for message in messages:
        if isinstance(message, ModelResponse):
            for part in message.parts:
                if isinstance(part, ToolCallPart) and part.tool_name == "python":
                    args = part.args
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except ValueError:
                            args = {"code": args}
                    cells.append(
                        AgentCell(
                            index=len(cells) + 1,
                            code=str((args or {}).get("code", "")),
                            output=outputs.get(part.tool_call_id),
                        )
                    )
    return cells
