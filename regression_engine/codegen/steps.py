"""Code for one test step, built from its execution evidence.

Actions come from the interactions the in-page recorder observed, not from
the agent's own code, and are filtered before use:

- verification steps (`assert_*`) must not change the page: any interaction
  the agent made during them is dropped;
- clicks that only focused a field the step then typed into are dropped,
  as are repeated identical inputs (only the last one counts);
- the plan's action must have been observed (a `fill` step must contain a
  fill, a `select` step a selection, ...), otherwise the step is rejected;
- input values come from the plan's step value (or, failing that, from the
  agent's reported value mapped back to test data), never from the browser.

JavaScript dialogs and new tabs seen in the step's browser events become
explicit handlers around the action that caused them; navigation becomes a
URL assertion that waits for the new page.
"""

import re
from dataclasses import dataclass, field

from regression_engine.agent.browser_session import POPUP_EVENT
from regression_engine.codegen.assertions import (
    Assertion,
    AssertionPlanner,
    Target,
    element_name,
    find_phrase,
    norm,
    snapshot_locator,
)
from regression_engine.codegen.common import GenerationError, identifier, py
from regression_engine.codegen.evidence import CaseEvidence, StepEvidence, url_path
from regression_engine.codegen.expectations import classify_clauses, is_prompt_in_history
from regression_engine.codegen.values import TestDataRefs
from regression_engine.models import ActionType, AssertionSource, CapturedElement, Interaction, LocatorStrategy

INPUT_ACTIONS = {"fill", "select"}
TRIGGER_ACTIONS = {"click", "press", "check", "uncheck", "submit", "select", "fill"}
ASSERT_ACTIONS = {ActionType.ASSERT_TEXT, ActionType.ASSERT_URL, ActionType.ASSERT_VISIBLE}
PAGE_ACTIONS = {"navigate", "wait", "scroll", "capture_screenshot", "screenshot"}  # agent-reported, not element actions
REQUIRED_FOR_PLAN_ACTION = {
    ActionType.FILL: {"fill"},
    ActionType.SELECT: {"select"},
    ActionType.CLICK: {"click", "check", "uncheck"},
    ActionType.PRESS: {"press"},
    ActionType.HOVER: {"hover"},
}
TEXT_ROLES = {"textbox", "searchbox", "combobox", "spinbutton"}
AGENT_INPUT_WORDS = ("fill", "type", "enter", "input", "select", "choose", "set")
DIALOG_EVENT = re.compile(r"^(alert|confirm|prompt|beforeunload) dialog opened: (.*)$", re.DOTALL)
RELOAD_KEY = re.compile(
    r"^\s*(?:f5|(?:ctrl|control|cmd|command|meta)\s*\+\s*(?:(?:f5|r)|shift\s*\+\s*r))\s*$", re.IGNORECASE
)
LOOKUP_SELECTION = re.compile(r'\blist "((.+?) - Current Selection: (.+?))"')
LINE_ITEM_ROW = re.compile(r"\bline item row for ([^\n.]+?)\.(?:\s|$)", re.IGNORECASE)
DISMISS_IN_CODE = re.compile(r"handleJavaScriptDialog[^\n]*accept\s*[=:]\s*(False|false)")
DISMISS_IN_PLAN = re.compile(r"\b(dismiss|cancel|reject|decline)\b", re.IGNORECASE)
MAX_EVENT_TEXT = 300
STAMP = re.compile(r"\d{14}")


SF_RECORD = re.compile(r"/(0[0-9A-Za-z]{14}|0[0-9A-Za-z]{17})(?=/|$)")
SF_COMPACT_RECORD = re.compile(r"/lightning/r/(0[0-9A-Za-z]{14}|0[0-9A-Za-z]{17})(?=/|$)")
SF_OBJECT_BY_PREFIX = {
    "00Q": "Lead",
    "006": "Opportunity",
    "0Q0": "Quote",
    "005": "User",
    "001": "Account",
    "003": "Contact",
}
USER_RECORD_HREF = re.compile(r"/lightning/r/(?:User/)?005[0-9A-Za-z]{12,15}(?:/|$)", re.IGNORECASE)
OPPORTUNITY_LINK_STEP = re.compile(
    r"click the opportunity link|opportunity link in (?:that|the) dialog",
    re.IGNORECASE,
)
ATTACHMENT_HREF = re.compile(r"/ContentDocument/|/lightning/r/069", re.IGNORECASE)
TIMESTAMP_TOKEN = re.compile(r"[^\s\"']*\{timestamp\}[^\s\"']*")
PY_STRING = re.compile(r"(['\"])(.*?)(?<!\\)\1")


def _stable_path(path: str | None) -> str | None:
    """Salesforce record IDs change on every run; keep the object path and allow any ID.

    Live Salesforce sometimes uses a compact record URL such as
    `/lightning/r/00Q.../view` instead of `/lightning/r/Lead/00Q.../view`.
    Both shapes are rewritten to the named object path; the runtime URL check
    accepts either form.
    """
    if not path:
        return path
    compact = SF_COMPACT_RECORD.search(path)
    if compact:
        obj = SF_OBJECT_BY_PREFIX.get(compact.group(1)[:3])
        if obj:
            path = f"{path[:compact.start()]}/lightning/r/{obj}/{compact.group(1)}{path[compact.end():]}"
    return SF_RECORD.sub("/[^/]+", path)


def _restore_timestamp(template: str, plan_text: str) -> str:
    """Keep `{timestamp}` in the script when the plan asked for a unique value."""
    if not template or "{timestamp}" not in (plan_text or "") or "{{" in template:
        return template
    return STAMP.sub("{timestamp}", template, count=1) if STAMP.search(template) else template


FIELD_NOISE = re.compile(r"\b(field|input|dropdown|option|visible label|button)\b")


def field_key(name: str | None) -> str:
    """Normalize a field or control name so 'Amount field' matches '*Amount'."""
    text = FIELD_NOISE.sub(" ", (name or "").lower().replace("*", " "))
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def same_field(left: str | None, right: str | None) -> bool:
    a, b = field_key(left), field_key(right)
    if not a or not b:
        return False
    return a == b or f" {a} " in f" {b} " or f" {b} " in f" {a} "


def collapse_reported_inputs(reported: list) -> list:
    """Keep the last reported value for each field.

    The Salesforce form finisher may re-enter a value the agent already typed.
    Those later reports describe the same observed fill, not a second field.
    """
    collapsed = []
    for action in reported:
        match = next((i for i, prev in enumerate(collapsed) if same_field(prev.target, action.target)), None)
        if match is None:
            collapsed.append(action)
        else:
            collapsed[match] = action
    return collapsed


def align_reported_inputs(field_names: list[str | None], reported: list) -> list | None:
    """Match each observed input to a reported value by field name, or None if any field is unmatched."""
    used: set[int] = set()
    aligned = []
    for name in field_names:
        exact = next((i for i, action in enumerate(reported) if i not in used and field_key(name) and field_key(name) == field_key(action.target)), None)
        found = exact if exact is not None else next(
            (i for i, action in enumerate(reported) if i not in used and same_field(name, action.target)), None
        )
        if found is None:
            return None
        used.add(found)
        aligned.append(reported[found])
    return aligned


ROLE_SUFFIX = {
    "textbox": "_field", "searchbox": "_field", "combobox": "_dropdown", "listbox": "_list", "button": "_button",
    "link": "_link", "checkbox": "_checkbox", "radio": "_radio", "switch": "_switch", "heading": "_heading",
    "dialog": "_dialog", "tab": "_tab", "menuitem": "_menu_item", "option": "_option",
}


@dataclass
class StepCode:
    step_id: str
    description: str
    expected: str | None
    lines: list[str] = field(default_factory=list)
    assertions: list[Assertion] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    uncovered: list[str] = field(default_factory=list)


def timestamp_templates(plan) -> list[str]:
    """Plan values that contain `{timestamp}`, longest first so emails win over names."""
    found: list[str] = []
    cases = plan.suite_cases or plan.test_cases
    for case in cases:
        for step in case.steps:
            for part in (step.description, step.value, step.expected_result):
                if part and "{timestamp}" in part:
                    found.extend(TIMESTAMP_TOKEN.findall(part))
    return sorted(set(found), key=len, reverse=True)


def stabilize_locator_timestamps(expression: str, templates: list[str]) -> str:
    """Replace a run-specific timestamp in a locator with the plan's `{timestamp}` value."""
    if not templates or not STAMP.search(expression):
        return expression

    def rewrite(match: re.Match) -> str:
        body = match.group(2)
        chosen = None
        for template in templates:
            prefix, suffix = template.split("{timestamp}", 1)
            pattern = re.escape(prefix) + r"\d{14}" + re.escape(suffix)
            if re.search(pattern, body):
                body = re.sub(pattern, "\0", body)
                chosen = template
        if chosen is None:
            return match.group(0)
        pieces = []
        parts = body.split("\0")
        for index, part in enumerate(parts):
            if part:
                pieces.append(py(part))
            if index < len(parts) - 1:
                pieces.append(f"value({py(chosen)})")
        return " + ".join(pieces) if pieces else py("")

    return PY_STRING.sub(rewrite, expression)


SF_RECORD_HREF = re.compile(r"/lightning/r/(0[0-9A-Za-z]{14}|0[0-9A-Za-z]{17})")


def stabilize_locator_record_ids(expression: str) -> str:
    """Replace a Salesforce record ID in a locator with the record's object prefix.

    Convert links are captured as `/lightning/r/006.../view`. That ID belongs to
    the AI run and is gone on the next script run. Opportunity IDs start with
    006, so the prefix still identifies the same link.
    """
    if not SF_RECORD_HREF.search(expression):
        return expression

    def rewrite(match: re.Match) -> str:
        body = match.group(2)
        found = SF_RECORD_HREF.search(body)
        if not found:
            return match.group(0)
        return py(f'a[href^="/lightning/r/{found.group(1)[:3]}"]')

    return PY_STRING.sub(rewrite, expression)


def _named_control_locator(element: CapturedElement) -> str | None:
    """Prefer the control's field name over the value currently shown on it.

    Lightning comboboxes display values such as ``--None--`` or ``Prospecting``.
    Several fields can show the same value, so a locator built from that text is
    not unique. The accessible name is the field label.
    """
    descriptor = element.descriptor
    if descriptor.tag == "button" and descriptor.name == "SaveEdit":
        return 'page.locator("button[name=\'SaveEdit\']")'
    if descriptor.tag == "button" and descriptor.accessible_name == "Save":
        return 'page.get_by_role("button", name="Save", exact=True)'
    if descriptor.tag == "body":
        return 'page.locator("body")'
    if (descriptor.accessible_name or "").strip() == "Add Products":
        return 'page.get_by_role("button", name="Add Products", exact=True)'
    name = (descriptor.accessible_name or "").strip()
    # Lookup inputs are also comboboxes, but their accessible name can be the
    # whole result list. Those keep the placeholder locator. Lightning picklists
    # are buttons whose visible text is the current value, not the field name.
    if descriptor.role == "combobox" and descriptor.tag == "button" and name:
        aria = 'button[aria-label="' + name.replace('"', '\\"') + '"]'
        return (
            f"page.get_by_role(\"combobox\", name={py(name)}, exact=True)"
            f".or_(page.locator({py(aria)}))"
        )
    if name.startswith("Show actions for ") and descriptor.role in ("button", "link"):
        return f"page.get_by_role({py(descriptor.role)}, name={py(name)}, exact=True)"
    if name.startswith("Edit Quantity"):
        return 'page.get_by_role("button", name=re.compile(r"^Edit Quantity"))'
    recommended = element.recommended
    if recommended and not recommended.unique and name and descriptor.role:
        return f"page.get_by_role({py(descriptor.role)}, name={py(name)}, exact=True)"
    return None


def locator_expression(element: CapturedElement) -> str:
    """The recommended locator, with one structurally different fallback chained by `.or_()`.

    Playwright's `.or_()` is a union, not a try/else. A fallback that matched one
    element when it was captured can match several later and make a unique
    recommended locator fail strict mode. Only a fallback that still names this
    element is chained.
    """
    named = _named_control_locator(element)
    if named:
        return named
    best = element.recommended
    semantic = best.strategy in (LocatorStrategy.ROLE, LocatorStrategy.LABEL, LocatorStrategy.PLACEHOLDER)
    fallbacks = [
        c for c in element.locators
        if c.playwright_python != best.playwright_python and c.unique and c.stable and c.strategy != best.strategy
        and _fallback_names_element(c, element)
    ]
    if semantic:
        fallbacks.sort(key=lambda c: c.strategy not in (LocatorStrategy.TEST_ID, LocatorStrategy.CSS))
    expression = best.playwright_python
    if fallbacks:
        expression += f".or_({fallbacks[0].playwright_python})"
    return expression


def _fallback_names_element(candidate, element: CapturedElement) -> bool:
    """True when the fallback identifies this element, not every control of the same style."""
    if candidate.strategy in (
        LocatorStrategy.ROLE, LocatorStrategy.LABEL, LocatorStrategy.PLACEHOLDER, LocatorStrategy.TEST_ID,
    ):
        return True
    selector = str(candidate.args.get("selector") or candidate.playwright_python)
    if SF_RECORD.search(selector):
        return False
    descriptor = element.descriptor
    tokens = (
        descriptor.id, descriptor.name, descriptor.test_id, descriptor.accessible_name, descriptor.label,
        descriptor.placeholder, descriptor.title, descriptor.text, descriptor.alt,
    )
    href = descriptor.href
    if href and not SF_RECORD.search(href):
        tokens += (href,)
    lowered = selector.lower()
    return any(token and str(token).lower() in lowered for token in tokens)


def typed_texts(evidence: CaseEvidence, refs: TestDataRefs) -> list[str]:
    """Everything the test case entered: plan step values and the agent's reported input values."""
    texts = [refs.resolve_public(s.value) or s.value for s in evidence.case.steps if s.value]
    texts += [a.value for s in [*evidence.setup_steps, *evidence.steps] for a in s.result.actions if a.value]
    return [t for t in texts if t]


class StepBuilder:
    def __init__(self, evidence: CaseEvidence, refs: TestDataRefs) -> None:
        self.evidence = evidence
        self.refs = refs
        self.planner = AssertionPlanner(typed_texts(evidence, refs))
        self.timestamp_templates = timestamp_templates(evidence.plan)
        self._nav_path: str | None = None

    def build(self, se: StepEvidence) -> StepCode:
        step = se.plan_step
        code = StepCode(step.id, step.description, step.expected_result)
        self._vars: dict[str, str] = {}
        self._declared: set[str] = set()
        self._used_names: set[str] = set()
        self._code = code

        interactions = self._drop_stray_record_navigation(se, self._select_interactions(se))
        targets = [Target(self._var(i.element_ref), self._element(i.element_ref).descriptor) for i in interactions]
        dialogs = self._dialogs(se)
        dialog_assertions = [(message or "", f"dialog: {message}") for _, message, _ in dialogs]
        engine_navigation = (
            step.action == ActionType.NAVIGATE and bool(step.value) and all(i.action == "verify" for i in interactions)
        )
        navigated = _stable_path(
            self._nav_path or (url_path(se.record.url_after) if engine_navigation else se.navigated_to)
        )

        scriptable, ai_judged = classify_clauses(step.expected_result)
        expected_assertions: list[Assertion] = []
        for clause in scriptable:
            expected_assertions += self.planner.for_expected(
                clause, se.snapshot, se.previous, navigated, targets, dialog_assertions
            )
        prompt_value = self._prompt_value(step, se)
        for clause in scriptable:
            if is_prompt_in_history(clause) and prompt_value:
                expected_assertions.append(self._prompt_history_assertion(clause, prompt_value))
        expected_assertions += self._emptied_quote_assertions(se, scriptable)
        expected_assertions += self._convert_choice_assertions(se, scriptable)
        if self._saved_quote_name(se):
            expected_assertions.append(Assertion(
                "expect(page, 'Quote is created and detail page loads').to_have_url("
                "path_pattern('/lightning/r/Quote/[^/]+/view'))",
                AssertionSource.EXPECTED_RESULT,
                expected="Quote is created and detail page loads",
                target="page",
            ))
        # Deduplicate assertion codes while preserving order
        seen_codes: set[str] = set()
        unique_assertions: list[Assertion] = []
        for assertion in expected_assertions:
            if assertion.code in seen_codes:
                continue
            seen_codes.add(assertion.code)
            unique_assertions.append(assertion)
        expected_assertions = []
        seen_codes = set()
        for assertion in unique_assertions:
            assertion = self._after_action_assertion(se, assertion)
            if assertion.code in seen_codes:
                continue
            seen_codes.add(assertion.code)
            expected_assertions.append(assertion)
        covered_targets = {a.target for a in expected_assertions}
        covered_clauses = {c for c in scriptable if any(a.expected == c for a in expected_assertions)}

        if engine_navigation:
            code.lines.append(f"page.goto(t.url({self.refs.expr(step.value)}))")
        else:
            self._actions(se, interactions, dialogs, covered_targets)
            quote_name = self._saved_quote_name(se)
            if quote_name:
                code.lines.append(f"open_saved_quote(page, {quote_name})")
            code.lines.append("complete_verification(page)")
            asks_refresh = re.search(r"\b(refresh|f5)\b", f"{step.description}\n{step.expected_result or ''}", re.IGNORECASE)
            if asks_refresh or any(self._reported_reload(se, i) for i in se.record.interactions):
                if not any("page.reload(" in line or ".press(" in line for line in code.lines):
                    code.lines.append("page.reload()")
                    code.lines.append("page.wait_for_load_state()")
        if navigated:
            url_checks = [a for a in expected_assertions if ".to_have_url(" in a.code]
            for assertion in url_checks or [
                Assertion(f"expect(page).to_have_url(path_pattern({py(_stable_path(navigated))}))", AssertionSource.NAVIGATION)
            ]:
                self._emit(assertion)
            expected_assertions = [a for a in expected_assertions if a not in url_checks]
            code.lines.append("page.wait_for_load_state()")
        if step.action in ASSERT_ACTIONS:
            self._plan_assertion(se, interactions)
        for assertion in expected_assertions:
            self._emit(assertion)

        for clause in ai_judged:
            code.lines.append(
                f"# AI-judged (verified during AI execution {self.evidence.execution.run_id}): {clause!r}"
            )
        if step.expected_result and step.action not in ASSERT_ACTIONS:
            for clause in scriptable:
                if clause in covered_clauses:
                    continue
                # Prompt-in-history may be covered by a custom assertion with the clause as expected
                if is_prompt_in_history(clause) and prompt_value:
                    continue
                if any(a.expected == clause for a in code.assertions):
                    continue
                # Generation only runs for passed AI executions: record as verified, do not block approval.
                code.lines.append(
                    f"# AI-verified (met in AI execution {self.evidence.execution.run_id}; "
                    f"not scriptable as a Playwright assertion): {clause!r}"
                )
        code.warnings = list(dict.fromkeys(code.warnings))
        return code

    def _prompt_value(self, step, se: StepEvidence) -> str | None:
        if step.value and "<secret:" not in step.value and "{{" not in step.value:
            text = step.value.strip()
            if len(text) >= 12:
                return text
        for action in se.result.actions:
            if action.value and action.action in ("fill", "type", "press_key") and len(action.value.strip()) >= 12:
                return action.value.strip()
        # Prefer the longest fill-like string from the step description quotes
        quoted = re.findall(r'"([^"]{12,})"', step.description or "")
        return max(quoted, key=len) if quoted else None

    @staticmethod
    def _prompt_history_assertion(clause: str, prompt: str) -> Assertion:
        # Use a stable distinctive prefix so minor chat chrome does not break the check
        sample = prompt if len(prompt) <= 80 else prompt[:80]
        return Assertion(
            f"expect(page.locator(\"body\"), {py(clause)}).to_contain_text({py(sample)}, "
            f"ignore_case=True, timeout=max(TIMEOUT_MS, 60_000))",
            AssertionSource.EXPECTED_RESULT,
            expected=clause,
            target="body",
        )

    # ------------------------------------------------------------------
    # Interactions
    # ------------------------------------------------------------------

    def _element(self, ref: str | None) -> CapturedElement:
        element = self.evidence.element(ref)
        if element is None or element.recommended is None:
            raise GenerationError(f"step {self._code.step_id}: element {ref} has no usable locator")
        if element.descriptor.in_iframe:
            raise GenerationError(f"step {self._code.step_id}: element {ref} is inside an iframe (not supported yet)")
        if element.needs_review:
            self._code.warnings.append(
                f"step {self._code.step_id}: element {ref} has no unique, stable locator; using "
                f"{element.recommended.playwright_python}"
            )
        return element

    def _var(self, ref: str) -> str:
        if ref not in self._vars:
            d = self._element(ref).descriptor
            name = d.accessible_name or d.label or d.placeholder or d.name or d.id or d.tag
            self._vars[ref] = identifier(name, ROLE_SUFFIX.get(d.role or "", ""), self._used_names)
        return self._vars[ref]

    def _declare(self, ref: str) -> str:
        var = self._var(ref)
        if var not in self._declared:
            self._declared.add(var)
            locator = stabilize_locator_record_ids(
                stabilize_locator_timestamps(locator_expression(self._element(ref)), self.timestamp_templates)
            )
            self._code.lines.append(f"{var} = {locator}  # {ref}")
        return var

    def _select_interactions(self, se: StepEvidence) -> list[Interaction]:
        step, code = se.plan_step, self._code
        items = [
            i.model_copy(update={"action": "verify"})
            if i.source.value == "agent_reported" and i.action in PAGE_ACTIONS else i
            for i in se.record.interactions if i.element_ref and not self._reported_reload(se, i)
        ]
        if step.action in ASSERT_ACTIONS:
            changed = [i for i in items if i.action != "verify"]
            if changed:
                code.warnings.append(
                    f"step {step.id}: ignored {len(changed)} interaction(s) the agent made during a verification step"
                )
            return [i for i in items if i.action == "verify"]

        items = self._single_upload(items)
        kept: list[Interaction] = []
        for index, item in enumerate(items):
            role = self._element(item.element_ref).descriptor.role
            later = items[index + 1:]
            if item.action == "click" and role in TEXT_ROLES and role != "combobox" and step.action != ActionType.CLICK:
                continue
            descriptor = self._element(item.element_ref).descriptor
            name = (descriptor.accessible_name or "").lower()
            if "verification code" in name or name == "verify":
                continue
            if item.action == "click" and descriptor.tag == "slot" and not (descriptor.accessible_name or descriptor.label or descriptor.name or descriptor.text):
                continue
            if item.action == "click" and descriptor.tag == "slot" and descriptor.visible is False:
                continue
            if item.trusted is False and item.action in INPUT_ACTIONS and any(
                    i.trusted and i.element_ref == item.element_ref for i in items[:index]):
                continue  # the page changed the field in reaction to the user (e.g. a chat box cleared after sending)
            if item.action == "fill" and item.trusted is False and item.details.get("value_present") is not True:
                continue  # Lightning comboboxes fire change events after an option click; those are not typed values
            if item.action in ("fill", "select", "check", "uncheck") and later and later[0].element_ref == item.element_ref \
                    and later[0].action == item.action:
                continue
            kept.append(item)

        last_input = {}
        for item in kept:
            if item.action in INPUT_ACTIONS and item.element_ref:
                last_input[item.element_ref] = item.sequence
        kept = [
            item for item in kept
            if item.action not in INPUT_ACTIONS or last_input.get(item.element_ref) == item.sequence
        ]

        required = REQUIRED_FOR_PLAN_ACTION.get(step.action)
        if required and not any(i.action in required for i in kept):
            observed = ", ".join(i.action for i in kept) or "nothing"
            raise GenerationError(
                f"step {step.id}: the plan action '{step.action.value}' was not observed in the browser (observed: {observed})"
            )
        if any(i.source.value == "agent_reported" and i.action not in ("verify", "hover") for i in kept):
            code.warnings.append(f"step {step.id}: an action was taken from the agent's report, not observed in the page")
        return kept

    @staticmethod
    def _reported_reload(se: StepEvidence, item: Interaction) -> bool:
        """A browser refresh the agent reported as a key press. It acts on the page, not on the linked element."""
        if item.source.value != "agent_reported" or not item.action.lower().startswith("press"):
            return False
        keys = [a.value or "" for a in se.result.actions if a.action.lower().startswith("press")]
        return bool(keys) and all(RELOAD_KEY.match(key) for key in keys)

    def _single_upload(self, items: list[Interaction]) -> list[Interaction]:
        """Keep the last upload of the step; `upload_attachment` also closes the upload dialog."""
        def descriptor(item):
            return self._element(item.element_ref).descriptor

        items = [
            i.model_copy(update={"action": "upload"}) if i.action == "fill" and descriptor(i).type == "file" else i
            for i in items
        ]
        uploads = [i for i in items if i.action == "upload"]
        if not uploads:
            return items
        dialog = {"done", "got it", "cancel and close"}
        return [
            i for i in items
            if (i is uploads[-1] if i.action == "upload"
                else not (i.action == "click" and (descriptor(i).accessible_name or "").strip().lower() in dialog))
        ]

    def _drop_stray_record_navigation(self, se: StepEvidence, interactions: list[Interaction]) -> list[Interaction]:
        """Drop navigation the engine added after the step had already reached the expected record.

        A verification step that ends on the Quote detail page must not replay a later
        click on the Opportunities tab, or the next step's trip back to that Quote.
        """
        self._nav_path = None
        expected = f"{se.plan_step.description}\n{se.plan_step.expected_result or ''}".lower()
        kept = list(interactions)
        after = (se.record.url_after or "").lower()
        before = (se.record.url_before or "").lower()
        if "convert" in expected and not OPPORTUNITY_LINK_STEP.search(expected):
            filtered = []
            dropped_owner = False
            for item in kept:
                element = self.evidence.element(item.element_ref)
                href = ((element.descriptor.href if element else None) or "")
                if item.action == "click" and USER_RECORD_HREF.search(href):
                    dropped_owner = True
                    continue
                filtered.append(item)
            if dropped_owner:
                kept = filtered
                self._nav_path = url_path(se.record.url_before)
                self._code.warnings.append(
                    f"step {se.plan_step.id}: ignored a click on the record owner that left the conversion confirmation"
                )
        if "quote detail" in expected and "/lightning/r/quote/" not in after:
            while kept:
                last = kept[-1]
                element = self.evidence.element(last.element_ref)
                href = ((element.descriptor.href if element else None) or "").lower()
                page_url = (last.page_url or "").lower()
                if last.action == "click" and "/lightning/o/" in href and "/lightning/r/quote/" in page_url:
                    self._nav_path = url_path(last.page_url)
                    kept.pop()
                    self._code.warnings.append(
                        f"step {se.plan_step.id}: ignored a navigation click that left the Quote detail page"
                    )
                    continue
                break
        if "save" in expected and "stage" in expected:
            trimmed = []
            saved = False
            dropped_reopen = False
            for item in kept:
                element = self.evidence.element(item.element_ref)
                name = ((element.descriptor.accessible_name if element else None) or "").lower()
                control = (element.descriptor.name if element else None) or ""
                if saved and item.action in ("click", "fill") and (
                    "edit stage" in name or name == "save" or control == "SaveEdit" or name == "amount"
                ):
                    dropped_reopen = True
                    continue
                trimmed.append(item)
                if item.action == "click" and (control == "SaveEdit" or name == "save"):
                    saved = True
            if dropped_reopen:
                kept = trimmed
                self._code.warnings.append(
                    f"step {se.plan_step.id}: ignored a later Edit Stage click that reopened the saved Opportunity form"
                )
        if "on the quote detail page" in expected and "/lightning/r/quote/" not in before:
            while kept and "/lightning/r/quote/" not in (kept[0].page_url or "").lower():
                kept.pop(0)
            if len(kept) != len(interactions):
                self._code.warnings.append(
                    f"step {se.plan_step.id}: ignored navigation back to the Quote that the previous step should still be on"
                )
        return kept

    def _templates(self, se: StepEvidence, interactions: list[Interaction]) -> dict[int, str]:
        inputs = [i for i in interactions if i.action in INPUT_ACTIONS]
        if not inputs:
            return {}
        if len(inputs) == 1 and se.plan_step.value is not None:
            return {inputs[0].sequence: se.plan_step.value}
        words = AGENT_INPUT_WORDS
        if inputs and all(i.action == "fill" for i in inputs):
            words = ("fill", "type", "enter", "input", "set")
        elif inputs and all(i.action == "select" for i in inputs):
            words = ("select", "choose")
        reported = collapse_reported_inputs([
            a for a in se.result.actions
            if a.value is not None
            and a.value != "<entered in terminal>"
            and "verification" not in (a.target or "").lower()
            and any(w in a.action.lower() for w in words)
        ])
        names = []
        for item in inputs:
            descriptor = self._element(item.element_ref).descriptor
            names.append(descriptor.accessible_name or descriptor.label or descriptor.name)
        aligned = align_reported_inputs(names, reported)
        if aligned is None and len(reported) == len(inputs):
            aligned = reported
        if aligned is None:
            raise GenerationError(
                f"step {se.plan_step.id}: {len(inputs)} value(s) were entered but they cannot be matched to the plan's "
                f"step value or the agent's reported values"
            )
        plan_text = "\n".join(part for part in (se.plan_step.description, se.plan_step.value) if part)
        return {
            i.sequence: _restore_timestamp(
                self.refs.template_from_agent(a.value, self._element(i.element_ref).descriptor.sensitive),
                plan_text,
            )
            for i, a in zip(inputs, aligned)
        }

    def _dialogs(self, se: StepEvidence) -> list[tuple[str, str | None, bool]]:
        """(type, message or None, accept) for each JavaScript dialog the step handled."""
        found = []
        cells = "\n".join(c.code for c in se.result.agent_cells)
        for event in se.result.page_events:
            match = DIALOG_EVENT.match(event)
            if not match:
                continue
            kind, message = match.groups()
            if kind == "prompt":
                raise GenerationError(f"step {se.plan_step.id}: prompt dialogs are not supported yet")
            if message.endswith("...") and len(message) >= MAX_EVENT_TEXT:
                message = None
            accept = kind == "alert" or not (DISMISS_IN_CODE.search(cells) or DISMISS_IN_PLAN.search(se.plan_step.description))
            found.append((kind, message, accept))
        if len(found) > 1:
            raise GenerationError(f"step {se.plan_step.id}: more than one JavaScript dialog in one step is not supported yet")
        return found

    def _actions(self, se: StepEvidence, interactions: list[Interaction], dialogs, covered_targets: set) -> None:
        code = self._code
        templates = self._templates(se, interactions)
        actionable = [i for i in interactions if i.action in TRIGGER_ACTIONS]
        trigger = actionable[-1] if actionable else None
        popup = any(e.startswith(POPUP_EVENT) for e in se.result.page_events)
        if (dialogs or popup) and trigger is None:
            raise GenerationError(f"step {se.plan_step.id}: a dialog or new tab opened but no action caused it")

        deleted_product = self._deleted_line_item(se)
        if deleted_product:
            code.lines.append(f"delete_quote_line_item(page, {py(deleted_product)})")
        for item in interactions:
            if item.action == "verify":
                continue
            element = self._element(item.element_ref)
            if deleted_product and item.action == "click" and self._line_item_delete_control(element):
                continue
            if item.action == "click" and self._opens_converted_opportunity(se, element):
                var = self._var(item.element_ref)
                ops, state = ["page = open_converted_opportunity(t)"], None
            elif item.action == "click" and self._duplicate_record_link(element):
                var = self._var(item.element_ref)
                name = element.descriptor.accessible_name or element.descriptor.text or ""
                ops, state = [f"click_named_record_link(page, {py(name)})"], None
            elif item.action == "click" and self._opens_quote_record(element):
                var = self._var(item.element_ref)
                ops, state = [f"click_quote_record(page, {self._quote_record_name(element)})"], None
            elif item.action == "upload" and self._is_plan_attachment(se):
                var = self._var(item.element_ref)
                ops, state = ["upload_attachment(page)"], None
            elif item.action == "click" and ATTACHMENT_HREF.search(element.descriptor.href or ""):
                var = self._var(item.element_ref)
                ops, state = ["open_attachment(page)"], None
            else:
                var = self._declare(item.element_ref)
                ops, state = self._operation(se, item, var, element, templates.get(item.sequence))
            indent = ""
            if item is trigger and popup:
                code.lines.append("with t.popup():")
                indent += "    "
            if item is trigger and dialogs:
                _, message, accept = dialogs[0]
                code.lines.append(f"{indent}with t.dialog(accept={accept}, message={py(message)}):")
                indent += "    "
                code.assertions.append(Assertion(f"dialog shown: {message}", AssertionSource.DIALOG))
            code.lines += [indent + op for op in ops]
            if item is trigger and popup:
                code.lines.append("page = t.page")
            if state and var not in covered_targets:
                self._emit(Assertion(state, AssertionSource.ACTION_STATE, target=var))

    def _deleted_line_item(self, se: StepEvidence) -> str | None:
        """The product whose Quote Line Item this step deleted from its row menu, as named in the plan."""
        product = LINE_ITEM_ROW.search(se.plan_step.description or "")
        if not product or "delete" not in se.plan_step.description.lower():
            return None
        clicked = {
            ((e.descriptor.role or ""), (e.descriptor.accessible_name or "").strip())
            for e in (self.evidence.element(i.element_ref) for i in se.record.interactions if i.action == "click") if e
        }
        return product.group(1).strip() if {("menuitem", "Delete"), ("button", "Delete")} <= clicked else None

    @staticmethod
    def _line_item_delete_control(element: CapturedElement) -> bool:
        return (element.descriptor.accessible_name or "").strip() in ("Show Actions", "Delete")

    @staticmethod
    def _emptied_quote_assertions(se: StepEvidence, clauses: list[str]) -> list[Assertion]:
        """Checks after the Quote's only line item was deleted, when the AI run saw a zero total."""
        aria = (se.snapshot.aria_snapshot if se.snapshot else None) or ""
        if "line item is removed" not in (se.plan_step.description or "").lower() or not re.search(
            r"Grand Total \D{0,4}0\.00\b", aria
        ):
            return []
        checks = []
        for clause in clauses:
            if "no longer visible in the list" in clause.lower():
                checks.append(Assertion("expect_no_line_items(page)", AssertionSource.EXPECTED_RESULT, expected=clause))
            elif "total is updated" in clause.lower():
                checks.append(Assertion("expect_zero_quote_total(page)", AssertionSource.EXPECTED_RESULT, expected=clause))
        return checks

    def _lookup_selection(self, se: StepEvidence) -> tuple[str, str, str] | None:
        """(list name, field label, record) of the lookup record this step chose, as the page showed it."""
        if se.snapshot is None:
            return None
        chosen = {
            self._reported_option(se, item, self._element(item.element_ref))
            for item in se.record.interactions if item.action == "click" and item.element_ref
        }
        for name, label, record in LOOKUP_SELECTION.findall(se.snapshot.aria_snapshot or ""):
            if record in chosen:
                return name, label, record
        return None

    def _operation(self, se: StepEvidence, item: Interaction, var: str, element: CapturedElement,
                   template: str | None) -> tuple[list[str], str | None]:
        step_id = se.plan_step.id
        d = element.descriptor
        action = item.action
        if action == "fill":
            if template is None:
                raise GenerationError(f"step {step_id}: no value for the input into {var}")
            if item.details.get("value_present") is False and self.refs.resolve_public(template) != "":
                raise GenerationError(f"step {step_id}: {var} was empty after the agent typed into it")
            expr = self.refs.expr(template)
            if self.refs.is_secret(template) or d.sensitive:
                return [f"{var}.fill({expr})"], f"expect({var}).not_to_be_empty()"
            field = (d.name or d.accessible_name or d.label or "").replace("*", "").strip().lower()
            if field == "amount":
                return [f"fill_lightning_amount({var}, {expr})"], f"expect({var}).to_have_value({expr})"
            if field == "quantity":
                return [f"{var}.fill({expr})"], f"expect({var}).not_to_be_empty()"
            lookup = self._lookup_selection(se) if d.role == "combobox" else None
            if lookup and same_field(d.accessible_name or d.label, lookup[1]):
                return [f"type_lookup({var}, {expr})"], f"expect({var}).to_have_value({expr})"
            return [f"{var}.fill({expr})"], f"expect({var}).to_have_value({expr})"
        if action == "select":
            if template is None:
                raise GenerationError(f"step {step_id}: no value for the selection in {var}")
            observed = item.details.get("selected_option") or {}
            resolved = self.refs.resolve_public(template)
            expr = self.refs.expr(template)
            if resolved is not None and observed and resolved not in (observed.get("text"), observed.get("value")):
                raise GenerationError(
                    f"step {step_id}: the agent selected {observed.get('text')!r} but the plan value is {resolved!r}"
                )
            if resolved is not None and observed and resolved == observed.get("value") != observed.get("text"):
                return [f"{var}.select_option(value={expr})"], f"expect({var}).to_have_value({expr})"
            return [f"{var}.select_option(label={expr})"], f"expect({var}.locator(\"option:checked\")).to_have_text({expr})"
        if action == "check":
            return [f"check_control({var})"], f"expect({var}).to_be_checked()"
        if action == "uncheck":
            return [f"uncheck_control({var})"], f"expect({var}).not_to_be_checked()"
        if action == "upload":
            from regression_engine.test_plan.agent_task import ATTACHMENT_FILE

            return [f"{var}.set_input_files({py(str(ATTACHMENT_FILE))})"], None
        if action == "click":
            option = self._reported_option(se, item, element)
            if option and self._quote_product_option(se, option):
                return [f"select_quote_product(page, {py(option)})"], None
            if option:
                return [f"click_listbox_option(page, {py(option)})"], None
            if (d.accessible_name or "") == "Save" and d.name != "SaveEdit":
                return ["click_visible_save(page)"], None
            return [f"{var}.click()"], None
        if action == "hover":
            return [f"{var}.hover()"], None
        if action == "press":
            keys = [k for k in item.details.get("keys") or [] if k]
            if not keys:
                raise GenerationError(f"step {step_id}: a key press without a key name")
            return [f"{var}.press({py(k)})" for k in keys], None
        if action == "submit":
            self._code.warnings.append(f"step {step_id}: the form was submitted by script, not by a user action")
            return [f"{var}.evaluate(\"form => form.requestSubmit()\")"], None
        raise GenerationError(f"step {step_id}: the action '{action}' cannot be reproduced yet")

    # ------------------------------------------------------------------
    # Assertions
    # ------------------------------------------------------------------

    def _saved_stage_assertion(self, step, assertion: Assertion) -> Assertion:
        """After Save, the Stage dropdown that showed Prospecting is gone. Check the saved value."""
        expected = f"{step.expected_result or ''}".lower()
        if "qualification" not in expected or "stage" not in expected:
            return assertion
        if ".to_be_visible()" not in assertion.code:
            return assertion
        blob = f"{assertion.code} {assertion.target or ''} {assertion.expected or ''}".lower()
        if "stage" not in blob and "prospecting" not in blob:
            return assertion
        message = py(assertion.expected or step.expected_result or "Stage Qualification")
        return Assertion(
            f"expect(page.get_by_role(\"main\"), {message}).to_contain_text('Qualification', "
            f"ignore_case=True, timeout=max(TIMEOUT_MS, 60_000))",
            assertion.source,
            assertion.expected,
            "page",
        )

    def _dialog_named(self, se: StepEvidence, name: str) -> bool:
        snapshot = se.snapshot
        if snapshot is None:
            return False
        if snapshot.aria_snapshot and f'dialog "{name}"' in snapshot.aria_snapshot:
            return True
        return any(
            element.role == "dialog" and (element.accessible_name or "") == name
            for element in snapshot.interactive_elements
        )

    def _saved_text_assertion(self, assertion: Assertion, text: str, scope: str = "page.locator(\"body\")") -> Assertion:
        message = py(assertion.expected or text)
        return Assertion(
            f"expect({scope}, {message}).to_contain_text({text}, "
            f"ignore_case=True, timeout=max(TIMEOUT_MS, 60_000))",
            assertion.source,
            assertion.expected,
            "page",
        )

    def _after_action_assertion(self, se: StepEvidence, assertion: Assertion) -> Assertion:
        """Replace checks that the page no longer supports after the recorded actions."""
        if self._deleted_line_item(se) and assertion.target in self._vars.values():
            # The menu and dialog are gone by now; delete_quote_line_item already required them.
            return Assertion("delete_quote_line_item", assertion.source, assertion.expected, emit=False)
        lookup = self._lookup_selection(se)
        clause = (assertion.expected or "").lower()
        if lookup and (lookup[2].lower() in clause or re.search(r"\b(selectable|selected|in the field)\b", clause)):
            # The search box and its results are gone once a record is chosen. Check the chosen record.
            return Assertion(
                f"expect(page.get_by_role('list', name={py(lookup[0])}, exact=True), "
                f"{py(assertion.expected)}).to_be_visible()",
                assertion.source,
                assertion.expected,
                "page",
            )
        assertion = self._saved_stage_assertion(se.plan_step, assertion)
        plan = se.plan_step
        description = plan.description or ""
        expected = plan.expected_result or ""
        blob = f"{description}\n{expected}".lower()
        before = (se.record.url_before or "").split("?", 1)[0]
        after = (se.record.url_after or "").split("?", 1)[0]
        form_closed = "save" in blob and bool(before and after and before != after)
        quote_detail = self._saved_quote_name(se) is not None
        navigated = bool(before and after and before != after)
        # Salesforce toast help text mentions "toast notification", but the page
        # does not show the word Toast. Check the saved record instead.
        if re.search(r"""to_contain_text\(['"]Toast['"]""", assertion.code):
            if "quote_{timestamp}" in blob or "quote name" in blob:
                return self._saved_text_assertion(assertion, "value('Quote_{timestamp}')")
            if "line item" in blob or "genwatt" in blob:
                return self._saved_text_assertion(assertion, "'GenWatt'", 'page.get_by_role("main")')
            word = "updated" if "updated" in blob else "created"
            return self._saved_text_assertion(assertion, py(word))
        if quote_detail and (
            ".not_to_be_empty()" in assertion.code
            or "input[@name='Name']" in assertion.code
            or (assertion.target in self._vars.values() and ".to_be_visible()" in assertion.code and "Name" in (assertion.target or ""))
        ):
            quote_name = self._saved_quote_name(se)
            return self._saved_text_assertion(assertion, quote_name, 'page.get_by_role("main")')
        opportunity_link_step = "opportunity link" in blob and "quote" in blob
        if opportunity_link_step and navigated and assertion.target in self._vars.values() and (
            ".to_be_visible()" in assertion.code or ".to_be_enabled()" in assertion.code
        ):
            return Assertion(
                f"expect(page.get_by_role(\"main\"), {py(assertion.expected or expected)}).to_contain_text('Opportunity', "
                f"ignore_case=True, timeout=max(TIMEOUT_MS, 60_000))",
                assertion.source,
                assertion.expected,
                "page",
            )
        if form_closed and assertion.target in self._vars.values() and (
            ".to_be_visible()" in assertion.code or ".not_to_be_empty()" in assertion.code
        ):
            if "quote_{timestamp}" in blob or "quote name" in blob:
                return self._saved_text_assertion(assertion, "value('Quote_{timestamp}')")
            return Assertion(
                f"expect(page.get_by_role(\"main\"), {py(assertion.expected or expected)}).to_be_visible()",
                assertion.source,
                assertion.expected,
                "page",
            )
        if (
            "add product" in blob
            and ".to_be_visible()" in assertion.code
            and (assertion.target or "").startswith("add_products")
            and self._dialog_named(se, "Add Products")
        ):
            message = py(assertion.expected or "Add Products")
            return Assertion(
                f"expect(page.get_by_role('dialog', name='Add Products', exact=True), {message}).to_be_visible()",
                assertion.source,
                assertion.expected,
                "page",
            )
        if "search results display the product" in (assertion.expected or "").lower():
            message = py(assertion.expected)
            return Assertion(
                f"expect(page.locator('body'), {message})"
                f".to_contain_text('GenWatt Diesel 1000kW', ignore_case=True, timeout=max(TIMEOUT_MS, 60_000))",
                assertion.source,
                assertion.expected,
                "page",
            )
        if (
            "product search or selection field is visible" in (assertion.expected or "").lower()
            and "name='Search'" in assertion.code
        ):
            message = py(assertion.expected or "Search Products")
            return Assertion(
                f"expect(page.get_by_placeholder('Search Products...'), {message}).to_be_visible()",
                assertion.source,
                assertion.expected,
                "page",
            )
        if "qualification" in expected.lower() and re.search(r"\b(refresh|f5)\b", blob):
            if "to_contain_text('Stage'" in assertion.code or 'to_contain_text("Stage"' in assertion.code:
                return self._saved_text_assertion(assertion, "'Qualification'", 'page.get_by_role("main")')
        return assertion

    @staticmethod
    def _is_plan_attachment(se: StepEvidence) -> bool:
        return "test_proposal.pdf" in f"{se.plan_step.description}\n{se.plan_step.expected_result or ''}"

    def _duplicate_record_link(self, element: CapturedElement) -> bool:
        """A record name shown twice on the same page cannot be clicked with a strict locator."""
        href = (element.descriptor.href or "").lower()
        recommended = element.recommended
        if element.descriptor.role != "link" or not href or href.startswith("javascript:"):
            return False
        if recommended is not None and recommended.unique:
            return False
        return "/lightning/r/" in href or bool(re.search(r"/lightning/r/[0-9a-z]{15,18}(?:/|$)", href))

    def _saved_quote_name(self, se: StepEvidence) -> str | None:
        """Quote creation returns to the Opportunity; the detail page has to be opened."""
        text = f"{se.plan_step.description or ''}\n{se.plan_step.expected_result or ''}"
        if "detail page" not in text.lower() or "save" not in text.lower():
            return None
        found = re.search(r"((?:Empty)?Quote_\{timestamp\})", text)
        if not found:
            return None
        return f"value({py(found.group(1))})"

    def _convert_choice_assertions(self, se: StepEvidence, clauses: list[str]) -> list[Assertion]:
        """The Convert dialog offers Create New or Choose Existing, not a list option named New."""
        snapshot = se.snapshot
        if snapshot is None:
            return []
        names = {
            (element.accessible_name or "").strip()
            for element in snapshot.interactive_elements
            if element.role == "radio"
        }
        if not {"Create New Account", "Choose Existing Account"} <= names:
            return []
        assertions = []
        for clause in clauses:
            if "create new or select existing" not in clause.lower():
                continue
            message = py(clause)
            assertions.append(Assertion(
                f"expect(page.get_by_role('radio', name='Create New Account', exact=True), {message}).to_be_visible()",
                AssertionSource.EXPECTED_RESULT, expected=clause, target="page",
            ))
            assertions.append(Assertion(
                f"expect(page.get_by_role('radio', name='Choose Existing Account', exact=True), {message}).to_be_visible()",
                AssertionSource.EXPECTED_RESULT, expected=clause, target="page",
            ))
        return assertions

    def _opens_quote_record(self, element: CapturedElement) -> bool:
        """The Quote name is also a toast link, so the record href is the unique target."""
        href = (element.descriptor.href or "").lower()
        name = element.descriptor.accessible_name or element.descriptor.text or ""
        if element.descriptor.role != "link" or href.startswith("javascript:"):
            return False
        return (
            "/lightning/r/quote/" in href
            or bool(re.search(r"/lightning/r/0q0[0-9a-z]{12,15}(?:/|$)", href))
            or name.startswith("Quote_")
        )

    def _quote_product_option(self, se: StepEvidence, option: str) -> bool:
        blob = f"{se.plan_step.description}\n{se.plan_step.expected_result or ''}".lower()
        return "genwatt" in (option or "").lower() or "add product" in blob or "search and select" in blob

    def _quote_record_name(self, element: CapturedElement) -> str:
        name = element.descriptor.accessible_name or element.descriptor.text or element.descriptor.title or ""
        if name.startswith("Quote_") and STAMP.search(name):
            return "value('Quote_{timestamp}')"
        return py(name)

    def _opens_converted_opportunity(self, se: StepEvidence, element: CapturedElement) -> bool:
        """The converted Opportunity link is not unique once earlier cases share the browser session."""
        text = f"{se.plan_step.description}\n{se.plan_step.expected_result or ''}"
        if not OPPORTUNITY_LINK_STEP.search(text):
            return False
        href = (element.descriptor.href or "").lower()
        name = (element.descriptor.accessible_name or element.descriptor.text or "").lower()
        if USER_RECORD_HREF.search(href) or "/account/" in href or "/contact/" in href or "/001" in href or "/003" in href:
            return False
        return (
            "/lightning/r/opportunity/" in href
            or bool(re.search(r"/lightning/r/006[0-9a-z]{12,15}(?:/|$)", href))
            or element.descriptor.role == "link"
            or "opportunity" in name
        )

    def _reported_option(self, se: StepEvidence, item: Interaction, element: CapturedElement) -> str | None:
        """Use the option the agent reported when a recycled Lightning item lost its original name."""
        if item.action != "click" or (element.descriptor.role or "") != "option":
            return None
        reported = [
            action.value for action in se.result.actions
            if action.value and action.action.lower() in ("choose", "choose_radio", "select", "click")
        ]
        clicks = [
            other for other in se.record.interactions
            if other.action == "click" and other.element_ref
            and (self.evidence.element(other.element_ref) or element).descriptor.role == "option"
        ]
        try:
            index = next(i for i, other in enumerate(clicks) if other.sequence == item.sequence)
        except StopIteration:
            return None
        if index < len(reported):
            return reported[index]
        return element.descriptor.accessible_name or element.descriptor.text

    def _emit(self, assertion: Assertion) -> None:
        if assertion.target and assertion.target in self._vars.values() and assertion.target not in self._declared:
            ref = next(r for r, v in self._vars.items() if v == assertion.target)
            self._declare(ref)
        if assertion.emit:
            self._code.lines.append(assertion.code)
        self._code.assertions.append(assertion)

    def _plan_assertion(self, se: StepEvidence, interactions: list[Interaction]) -> None:
        step = se.plan_step
        message = py(step.expected_result or step.description)
        verified = [i for i in interactions if i.action == "verify"]
        target_var = self._var(verified[0].element_ref) if verified else None
        if step.action == ActionType.ASSERT_URL:
            if not step.value:
                raise GenerationError(f"step {step.id}: assert_url without a value")
            code = f"expect(page, {message}).to_have_url(re.compile(re.escape({self.refs.expr(step.value)})))"
        elif step.action == ActionType.ASSERT_TEXT:
            if not step.value:
                raise GenerationError(f"step {step.id}: assert_text without a value")
            expr = self.refs.expr(step.value)
            text = self.refs.resolve_public(step.value)
            holder = self._element(verified[0].element_ref).descriptor if verified else None
            if target_var and holder and text and text.casefold() in (holder.text or holder.accessible_name or "").casefold():
                code = f"expect({target_var}, {message}).to_contain_text({expr})"
            else:
                code, target_var = f"expect(page.locator(\"body\"), {message}).to_contain_text({expr})", None
        else:
            locator = target_var
            if locator is None and se.snapshot and step.target:
                for d in se.snapshot.interactive_elements:
                    name = element_name(d)
                    if name and find_phrase(norm(step.target), name):
                        locator = snapshot_locator(d, se.snapshot)
                        if locator:
                            break
            if locator is None:
                raise GenerationError(f"step {step.id}: the element to check for visibility was not identified")
            code, target_var = f"expect({locator}, {message}).to_be_visible()", target_var
        self._emit(Assertion(code, AssertionSource.PLAN_ASSERTION, step.expected_result or step.description, target_var))
