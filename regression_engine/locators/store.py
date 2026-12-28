"""Per-test-case locator store, persisted as `locators.json`.

Every element the test case used is registered once under a short reference
(E1, E2, ...) with its descriptor and ranked locators; steps refer to
elements by that reference. The same element reached again in a later step
(same page path and same recommended locator) reuses its reference.
"""

from pathlib import Path
from urllib.parse import urlsplit

from regression_engine.models import CapturedElement, ElementDescriptor, LocatorCandidate, LocatorMap, StepLocatorRecord
from regression_engine.redaction import Redactor
from regression_engine.utils import utc_now, write_json


class LocatorStore:
    def __init__(self, path: Path, locator_map: LocatorMap, redactor: Redactor) -> None:
        self.path = path
        self.map = locator_map
        self.redactor = redactor
        self._by_key: dict[tuple[str, str], str] = {}
        self._by_dom_ref: dict[str, str] = {}

    def register(
        self,
        dom_ref: str | None,
        page_url: str | None,
        descriptor: ElementDescriptor,
        ranked: list[LocatorCandidate],
        recommended: LocatorCandidate | None,
        needs_review: bool,
        step_id: str,
    ) -> str:
        path = urlsplit(page_url or "").path
        identity = recommended.playwright_python if recommended and recommended.unique else "|".join(
            part for part in (descriptor.role or "", descriptor.accessible_name or "", descriptor.xpath or "") if part
        )
        key = (path, identity)
        reused = self._by_dom_ref.get(dom_ref) if dom_ref else None
        previous = self.map.elements.get(reused) if reused else None
        if previous and (
            previous.descriptor.role != descriptor.role
            or previous.descriptor.accessible_name != descriptor.accessible_name
        ):
            # Lightning reuses combobox item nodes. A recycled node with a new name is a new element.
            reused = None
        ref = reused or self._by_key.get(key)
        if ref is None:
            ref = f"E{len(self.map.elements) + 1}"
        previous = self.map.elements.get(ref)
        used = list(previous.used_in_steps) if previous else []
        if step_id not in used:
            used.append(step_id)
        self.map.elements[ref] = CapturedElement(
            ref=ref,
            page_url=page_url,
            descriptor=descriptor,
            locators=ranked,
            recommended=recommended,
            needs_review=needs_review,
            used_in_steps=used,
        )
        self._by_key[key] = ref
        if dom_ref:
            self._by_dom_ref[dom_ref] = ref
        return ref

    def add_step(self, record: StepLocatorRecord) -> None:
        self.map.steps = [s for s in self.map.steps if s.step_id != record.step_id] + [record]

    def save(self) -> None:
        self.map.generated_at = utc_now()
        write_json(self.path, self.redactor.data(self.map.model_dump(mode="json")))
