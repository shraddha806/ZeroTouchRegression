"""Locator management during AI execution.

Ties DOM capture to the test steps. After each step it collects the
interactions the in-page recorder observed, describes elements the agent
only inspected (verification steps, from the agent's reported selector),
builds and verifies locator candidates, registers the elements, writes a
DOM snapshot and updates `locators.json`.

Capture problems are recorded on the step as page events; they never change
a step's verdict.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

from playwright.async_api import BrowserContext, Page

from regression_engine.dom.capture import DomCapture, RecordedEvent
from regression_engine.dom.interactions import group_events, infer_action
from regression_engine.dom.sanitize import sanitize_data, sanitize_url
from regression_engine.locators.identifier import LocatorIdentifier
from regression_engine.locators.store import LocatorStore
from regression_engine.models import (
    ElementDescriptor,
    Interaction,
    InteractionSource,
    LocatorMap,
    StepLocatorRecord,
    StepResult,
    TestStep,
)
from regression_engine.redaction import Redactor
from regression_engine.utils import safe_name

logger = logging.getLogger(__name__)

EVENT_FLUSH_S = 0.2
VERIFY_ACTIONS = ("verif", "assert", "observe", "inspect", "read")
PAGE_ACTIONS = ("navigate", "goto", "go_to", "open", "wait", "scroll", "screenshot", "reload")  # not done to an element


class LocatorManager:
    def __init__(
        self,
        case_dir: Path,
        locator_map: LocatorMap,
        plan_steps: dict[str, TestStep],
        redactor: Redactor,
        dialog_open: Callable[[], Awaitable[bool]],
        snapshots: bool = True,
        max_elements: int = 300,
    ) -> None:
        self.case_dir = case_dir
        self.plan_steps = plan_steps
        self.redactor = redactor
        self.dialog_open = dialog_open
        self.snapshots = snapshots
        self.capture = DomCapture(redactor, max_elements)
        self.identifier = LocatorIdentifier(redactor)
        self.store = LocatorStore(case_dir / "locators.json", locator_map, redactor)
        self.sequence = 0
        self._filled: set[str] = set()

    @property
    def path(self) -> Path:
        return self.store.path

    async def install(self, context: BrowserContext) -> None:
        await self.capture.install(context)

    def discard_pending(self) -> None:
        """Forget events not caused by a test step (e.g. while the application was being opened)."""
        self.capture.drain()

    async def capture_step(self, step: StepResult, page: Page | None) -> list[str]:
        """Record the step's interactions, locators and DOM snapshot. Returns capture problems."""
        problems: list[str] = []
        await asyncio.sleep(EVENT_FLUSH_S)
        events = self.capture.drain()
        dialog = await self.dialog_open()

        interactions: list[Interaction] = []
        for group in group_events(events):
            action, details = infer_action(group)
            if action == "fill" and group.types == ["change"] and group.ref in self._filled:
                continue  # the field committing an earlier fill when focus moved on
            if action == "fill":
                self._filled.add(group.ref)
            event = group.last
            trusted = details.pop("trusted", None)
            element_ref = await self._register(event, step.step_id, verify=not dialog)
            interactions.append(self._interaction(step.step_id, action, element_ref, group.types, event, details, trusted))

        if not interactions and page is not None and not dialog:
            action = self._reported_action(step)
            for element in step.elements:
                if not element.css_selector:
                    continue
                event = await self.capture.describe_selector(page, element.css_selector)
                if event is None:
                    problems.append(f"locator capture: the agent's selector {element.css_selector!r} matched no element")
                    continue
                element_ref = await self._register(event, step.step_id, verify=True)
                interactions.append(self._interaction(
                    step.step_id, action, element_ref, [], event, {}, None, InteractionSource.AGENT_REPORTED
                ))

        snapshot_path = None
        if self.snapshots and page is not None:
            if dialog:
                problems.append("DOM snapshot skipped: a JavaScript dialog is open")
            else:
                path = self.case_dir / "dom" / f"{step.order:02d}_{safe_name(step.step_id)}.json"
                result = await self.capture.snapshot(page, path.stem, step.step_id, path)
                if isinstance(result, str):
                    problems.append(result)
                else:
                    snapshot_path = path.relative_to(self.case_dir).as_posix()

        plan_step = self.plan_steps.get(step.step_id)
        step.element_refs = list(dict.fromkeys(i.element_ref for i in interactions if i.element_ref))
        step.dom_snapshot = snapshot_path
        self.store.add_step(StepLocatorRecord(
            step_id=step.step_id,
            order=step.order,
            description=plan_step.description if plan_step else step.description,
            action=step.action,
            target=plan_step.target if plan_step else None,
            value_template=plan_step.value if plan_step else None,
            expected_result=step.expected_result,
            executed_by=step.executed_by.value if step.executed_by else None,
            status=step.status.value,
            url_before=sanitize_url(step.url_before),
            url_after=sanitize_url(step.url_after),
            dom_snapshot=snapshot_path,
            interactions=interactions,
            agent_actions=[
                sanitize_data({"action": a.action, "target": a.target, "executed_by": a.executed_by.value}, self.redactor)
                for a in step.actions
            ],
        ))
        self.store.save()
        return problems

    def update_status(self, step: StepResult) -> None:
        """Record the step's final status once its verdict is known."""
        for record in self.store.map.steps:
            if record.step_id == step.step_id:
                record.status = step.status.value
                self.store.save()
                return

    async def _register(self, event: RecordedEvent, step_id: str, verify: bool) -> str | None:
        payload = event.payload
        if "descriptor" not in payload:
            return None
        raw = ElementDescriptor(**payload["descriptor"])
        candidates = self.identifier.candidates(raw, payload.get("counts"))
        original = list(candidates)
        if verify and candidates and await self.capture.is_alive(event.frame, event.ref):
            verified = await self.capture.verify(event.frame, event.ref, candidates)
            # A menu option can vanish as soon as it is chosen. Keep the descriptor
            # locators when verification finds nothing, instead of saving no locator.
            candidates = verified or original
        ranked = self.identifier.rank(candidates)
        recommended, needs_review = self.identifier.recommend(ranked)
        descriptor = ElementDescriptor(**sanitize_data(payload["descriptor"], self.redactor))
        page_url = sanitize_url(payload.get("url"))
        return self.store.register(event.ref, page_url, descriptor, ranked, recommended, needs_review, step_id)

    def _interaction(
        self,
        step_id: str,
        action: str,
        element_ref: str | None,
        events: list[str],
        event: RecordedEvent,
        details: dict,
        trusted: bool | None,
        source: InteractionSource = InteractionSource.RECORDED,
    ) -> Interaction:
        self.sequence += 1
        return Interaction(
            sequence=self.sequence,
            step_id=step_id,
            action=action,
            element_ref=element_ref,
            events=events,
            page_url=sanitize_url(event.payload.get("url")),
            details=sanitize_data(details, self.redactor),
            trusted=trusted,
            source=source,
        )

    @staticmethod
    def _reported_action(step: StepResult) -> str:
        if step.action and step.action.startswith("assert"):
            return "verify"
        actions = [a.action.lower() for a in step.actions if not any(w in a.action.lower() for w in PAGE_ACTIONS)]
        reported = actions[0] if actions else "verify"
        return "verify" if any(word in reported for word in VERIFY_ACTIONS) else reported
