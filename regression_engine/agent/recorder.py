"""Execution recording.

Holds the `TestCaseResult` for one test case and rewrites
`output/runs/<run_id>/<test_case_id>/execution.json` after every change, so
the status of every step is always visible on disk while the run is in
progress and survives a crash or Ctrl+C. Secret values are scrubbed from
everything written.
"""

from collections.abc import Callable
from pathlib import Path

from regression_engine.models import Status, StepResult, TestCaseResult
from regression_engine.redaction import Redactor
from regression_engine.utils import duration_ms, utc_now, write_json


class ExecutionRecorder:
    def __init__(
        self,
        result: TestCaseResult,
        case_dir: Path,
        redactor: Redactor,
        on_step_update: Callable[[StepResult], None] | None = None,
    ) -> None:
        self.result = result
        self.case_dir = case_dir
        self.screenshots_dir = case_dir / "screenshots"
        self.redactor = redactor
        self.on_step_update = on_step_update
        self.case_dir.mkdir(parents=True, exist_ok=True)
        self.result.artifacts_dir = str(case_dir)

    @property
    def path(self) -> Path:
        return self.case_dir / "execution.json"

    def save(self) -> None:
        write_json(self.path, self.redactor.data(self.result.model_dump(mode="json")))

    def screenshot_path(self, name: str) -> Path:
        return self.screenshots_dir / f"{name}.png"

    def relative(self, path: Path) -> str:
        return path.relative_to(self.case_dir).as_posix()

    def start_case(self) -> None:
        self.result.status = Status.RUNNING
        self.save()

    def start_step(self, step: StepResult) -> None:
        step.status = Status.RUNNING
        step.started_at = utc_now()
        self.save()
        self._notify(step)

    def finish_step(self, step: StepResult, status: Status, error: str | None = None) -> None:
        step.status = status
        if error:
            step.error = self.redactor.text(error)
        step.finished_at = utc_now()
        step.duration_ms = duration_ms(step.started_at, step.finished_at)
        self.save()
        self._notify(step)

    def skip_remaining(self, reason: str) -> None:
        for step in [*self.result.setup_step_results, *self.result.step_results]:
            if step.status == Status.PENDING:
                step.status = Status.SKIPPED
                step.error = reason
                self._notify(step)
        self.save()

    def finish_case(self, error: str | None = None) -> None:
        result = self.result
        if error:
            result.error = self.redactor.text(error)
        result.finished_at = utc_now()
        result.duration_ms = duration_ms(result.started_at, result.finished_at)
        result.status = self._case_status()
        self.save()

    def _case_status(self) -> Status:
        statuses = {s.status for s in [*self.result.setup_step_results, *self.result.step_results]}
        if self.result.error or Status.ERROR in statuses or statuses & {Status.PENDING, Status.RUNNING}:
            return Status.ERROR
        if Status.FAILED in statuses or any(c.met is False for c in self.result.expected_results):
            return Status.FAILED
        if Status.RECOVERED in statuses:
            return Status.RECOVERED
        if statuses <= {Status.PASSED}:
            return Status.PASSED
        return Status.ERROR

    def _notify(self, step: StepResult) -> None:
        if self.on_step_update:
            self.on_step_update(step)
