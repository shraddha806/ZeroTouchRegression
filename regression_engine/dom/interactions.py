"""Turning raw recorder events into the interaction sequence of a step.

Consecutive events on the same element form one interaction (a click
followed by typing in a field is one `fill`; a click that toggles a checkbox
and its `change` event is one `check`). Key presses and form submissions
are kept as their own interactions so a script can replay them in order.
"""

from dataclasses import dataclass, field
from typing import Any

from regression_engine.dom.capture import RecordedEvent

TEXT_INPUT_TYPES = {None, "", "text", "email", "password", "search", "tel", "url", "number", "date", "datetime-local",
                    "month", "week", "time", "color"}


@dataclass
class EventGroup:
    kind: str
    events: list[RecordedEvent] = field(default_factory=list)

    @property
    def ref(self) -> str | None:
        return self.events[0].ref

    @property
    def last(self) -> RecordedEvent:
        """The group element's latest described event (its state after the interaction)."""
        for event in reversed(self.events):
            if event.ref == self.ref and "descriptor" in event.payload:
                return event
        return self.events[0]

    @property
    def types(self) -> list[str]:
        return [e.type for e in self.events]


def _kind(event: RecordedEvent) -> str:
    if event.type == "keydown":
        return "key"
    if event.type == "submit":
        return "submit"
    return "interact"


def group_events(events: list[RecordedEvent]) -> list[EventGroup]:
    groups: list[EventGroup] = []
    for event in events:
        if not event.ref:
            continue
        kind = _kind(event)
        if kind == "submit" and groups:
            groups[-1].events.append(event)
            continue
        current = groups[-1] if groups else None
        if current and current.kind == kind and current.ref == event.ref:
            current.events.append(event)
        else:
            groups.append(EventGroup(kind, [event]))
    return groups


def infer_action(group: EventGroup) -> tuple[str, dict[str, Any]]:
    """The Playwright-level action a group represents, with non-sensitive details."""
    payload = group.last.payload
    d = payload.get("descriptor") or {}
    types = group.types
    details: dict[str, Any] = {}
    if "submit" in types and group.kind != "submit":
        details["submits_form"] = True
    trusted = [e.payload.get("details", {}).get("trusted") for e in group.events]
    details["trusted"] = all(t is not False for t in trusted)
    via_label = next((e.payload.get("details", {}).get("via_label") for e in group.events
                      if e.payload.get("details", {}).get("via_label")), None)
    if via_label:
        details["via_label"] = via_label

    if group.kind == "key":
        details["keys"] = [e.payload.get("details", {}).get("key") for e in group.events]
        return "press", details
    if group.kind == "submit":
        return "submit", details

    tag, input_type, role = d.get("tag"), d.get("type"), d.get("role")
    if input_type in ("checkbox", "radio") or role in ("checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio"):
        details["checked"] = d.get("checked")
        return ("check" if d.get("checked") is not False else "uncheck"), details
    if tag == "select":
        if d.get("selected_option"):
            details["selected_option"] = d["selected_option"]
        return "select", details
    edits = {"input", "change"} & set(types)
    is_text = tag == "textarea" or (tag == "input" and input_type in TEXT_INPUT_TYPES) or role in ("textbox", "searchbox", "combobox")
    if edits and (is_text or d.get("value_present") is not None):
        details["value_present"] = d.get("value_present")
        return "fill", details
    if input_type == "file" and "change" in types:
        return "upload", details
    if "click" in types:
        return "click", details
    if edits:
        details["value_present"] = d.get("value_present")
        return "fill", details
    return types[-1] if types else "interact", details
