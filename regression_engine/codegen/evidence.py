"""Everything known about one AI execution of a test case, aligned by step.

Sources: the original test plan, `execution.json` (step statuses, browser
events, the agent's reported actions and code), `locators.json` (observed
interactions and ranked locators) and the per-step DOM snapshots.
"""

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import ValidationError

from regression_engine.locators.identifier import with_fallback_locators
from regression_engine.models import (
    CapturedElement,
    DomSnapshot,
    LocatorMap,
    StepLocatorRecord,
    StepResult,
    TestCase,
    TestCaseResult,
    TestPlan,
    TestStep,
)
from regression_engine.test_plan.setup import setup_steps

EXECUTION_FILE = "execution.json"
LOCATORS_FILE = "locators.json"


class EvidenceError(Exception):
    pass


def url_path(url: str | None) -> str | None:
    return urlsplit(url).path or "/" if url else None


@dataclass
class StepEvidence:
    plan_step: TestStep
    result: StepResult
    record: StepLocatorRecord
    snapshot: DomSnapshot | None
    previous: DomSnapshot | None

    @property
    def navigated_to(self) -> str | None:
        """The new URL path when the step changed pages, else None."""
        before, after = url_path(self.record.url_before), url_path(self.record.url_after)
        return after if after and after != before else None


@dataclass
class CaseEvidence:
    plan: TestPlan
    case: TestCase
    case_dir: Path
    execution: TestCaseResult
    locators: LocatorMap
    steps: list[StepEvidence]
    setup_steps: list[StepEvidence] = field(default_factory=list)

    def element(self, ref: str | None) -> CapturedElement | None:
        return self.locators.elements.get(ref) if ref else None

    @property
    def final_snapshot(self) -> DomSnapshot | None:
        return next((s.snapshot for s in reversed(self.steps) if s.snapshot), None)


def _read(path: Path, model):
    if not path.is_file():
        raise EvidenceError(f"{path.name} not found in {path.parent}")
    try:
        return model.model_validate_json(path.read_text(encoding="utf-8"))
    except (ValidationError, ValueError) as exc:
        raise EvidenceError(f"{path} is not a valid {model.__name__}: {exc}") from exc


def load_execution(case_dir: Path) -> TestCaseResult:
    return _read(case_dir / EXECUTION_FILE, TestCaseResult)


def load_evidence(plan: TestPlan, case: TestCase, case_dir: Path, execution: TestCaseResult | None = None) -> CaseEvidence:
    execution = execution or load_execution(case_dir)
    locators = _read(case_dir / LOCATORS_FILE, LocatorMap)
    locators.elements = {ref: with_fallback_locators(element) for ref, element in locators.elements.items()}
    results = {s.step_id: s for s in [*execution.setup_step_results, *execution.step_results]}
    records = {s.step_id: s for s in locators.steps}

    def one(plan_step: TestStep, previous: DomSnapshot | None) -> tuple[StepEvidence, DomSnapshot | None]:
        if plan_step.id not in results or plan_step.id not in records:
            raise EvidenceError(f"step {plan_step.id} of the plan has no execution or locator record")
        record = records[plan_step.id]
        snapshot = None
        if record.dom_snapshot:
            path = case_dir / record.dom_snapshot
            snapshot = _read(path, DomSnapshot) if path.is_file() else None
        return StepEvidence(plan_step, results[plan_step.id], record, snapshot, previous), snapshot or previous

    steps: list[StepEvidence] = []
    setup_evidence: list[StepEvidence] = []
    previous: DomSnapshot | None = None
    for setup_id, _other, plan_step in setup_steps(plan, case):
        evidence_step, previous = one(plan_step.model_copy(update={"id": setup_id}), previous)
        setup_evidence.append(evidence_step)
    for plan_step in case.steps:
        evidence_step, previous = one(plan_step, previous)
        steps.append(evidence_step)
    return CaseEvidence(plan, case, case_dir, execution, locators, steps, setup_evidence)
