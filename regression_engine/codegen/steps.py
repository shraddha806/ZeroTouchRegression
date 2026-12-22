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
DISMISS_IN_CODE = re.compile(r"handleJavaScriptDialog[^\n]*accept\s*[=:]\s*(False|false)")
DISMISS_IN_PLAN = re.compile(r"\b(dismiss|cancel|reject|decline)\b", re.IGNORECASE)
MAX_EVENT_TEXT = 300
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


def locator_expression(element: CapturedElement) -> str:
    """The recommended locator, with one structurally different fallback chained by `.or_()`."""
    best = element.recommended
    semantic = best.strategy in (LocatorStrategy.ROLE, LocatorStrategy.LABEL, LocatorStrategy.PLACEHOLDER)
    fallbacks = [
        c for c in element.locators
        if c.playwright_python != best.playwright_python and c.unique and c.stable and c.strategy != best.strategy
    ]
    if semantic:
        fallbacks.sort(key=lambda c: c.strategy not in (LocatorStrategy.TEST_ID, LocatorStrategy.CSS))
    expression = best.playwright_python
    if fallbacks:
        expression += f".or_({fallbacks[0].playwright_python})"
    return expression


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

    def build(self, se: StepEvidence) -> StepCode:
        step = se.plan_step
        code = StepCode(step.id, step.description, step.expected_result)
        self._vars: dict[str, str] = {}
        self._declared: set[str] = set()
        self._used_names: set[str] = set()
        self._code = code

        interactions = self._select_interactions(se)
        targets = [Target(self._var(i.element_ref), self._element(i.element_ref).descriptor) for i in interactions]
        dialogs = self._dialogs(se)
        dialog_assertions = [(message or "", f"dialog: {message}") for _, message, _ in dialogs]
        engine_navigation = (
            step.action == ActionType.NAVIGATE and bool(step.value) and all(i.action == "verify" for i in interactions)
        )
        navigated = url_path(se.record.url_after) if engine_navigation else se.navigated_to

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
        # Deduplicate assertion codes while preserving order
        seen_codes: set[str] = set()
        unique_assertions: list[Assertion] = []
        for assertion in expected_assertions:
            if assertion.code in seen_codes:
                continue
            seen_codes.add(assertion.code)
            unique_assertions.append(assertion)
        expected_assertions = unique_assertions
        covered_targets = {a.target for a in expected_assertions}
        covered_clauses = {c for c in scriptable if any(a.expected == c for a in expected_assertions)}

        if engine_navigation:
            code.lines.append(f"page.goto(t.url({self.refs.expr(step.value)}))")
        else:
            self._actions(se, interactions, dialogs, covered_targets)
        if navigated:
            url_checks = [a for a in expected_assertions if ".to_have_url(" in a.code]
            for assertion in url_checks or [
                Assertion(f"expect(page).to_have_url(path_pattern({py(navigated)}))", AssertionSource.NAVIGATION)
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
            self._code.lines.append(f"{var} = {locator_expression(self._element(ref))}  # {ref}")
        return var

    def _select_interactions(self, se: StepEvidence) -> list[Interaction]:
        step, code = se.plan_step, self._code
        items = [
            i.model_copy(update={"action": "verify"})
            if i.source.value == "agent_reported" and i.action in PAGE_ACTIONS else i
            for i in se.record.interactions if i.element_ref
        ]
        if step.action in ASSERT_ACTIONS:
            changed = [i for i in items if i.action != "verify"]
            if changed:
                code.warnings.append(
                    f"step {step.id}: ignored {len(changed)} interaction(s) the agent made during a verification step"
                )
            return [i for i in items if i.action == "verify"]

        kept: list[Interaction] = []
        for index, item in enumerate(items):
            role = self._element(item.element_ref).descriptor.role
            later = items[index + 1:]
            if item.action == "click" and role in TEXT_ROLES and step.action != ActionType.CLICK:
                continue
            if item.trusted is False and item.action in INPUT_ACTIONS and any(
                    i.trusted and i.element_ref == item.element_ref for i in items[:index]):
                continue  # the page changed the field in reaction to the user (e.g. a chat box cleared after sending)
            if item.action in ("fill", "select", "check", "uncheck") and later and later[0].element_ref == item.element_ref \
                    and later[0].action == item.action:
                continue
            kept.append(item)

        required = REQUIRED_FOR_PLAN_ACTION.get(step.action)
        if required and not any(i.action in required for i in kept):
            observed = ", ".join(i.action for i in kept) or "nothing"
            raise GenerationError(
                f"step {step.id}: the plan action '{step.action.value}' was not observed in the browser (observed: {observed})"
            )
        if any(i.source.value == "agent_reported" and i.action not in ("verify", "hover") for i in kept):
            code.warnings.append(f"step {step.id}: an action was taken from the agent's report, not observed in the page")
        return kept

    def _templates(self, se: StepEvidence, interactions: list[Interaction]) -> dict[int, str]:
        inputs = [i for i in interactions if i.action in INPUT_ACTIONS]
        if not inputs:
            return {}
        if len(inputs) == 1 and se.plan_step.value is not None:
            return {inputs[0].sequence: se.plan_step.value}
        reported = [
            a for a in se.result.actions
            if a.value is not None and any(w in a.action.lower() for w in AGENT_INPUT_WORDS)
        ]
        if len(reported) != len(inputs):
            raise GenerationError(
                f"step {se.plan_step.id}: {len(inputs)} value(s) were entered but they cannot be matched to the plan's "
                f"step value or the agent's reported values"
            )
        return {
            i.sequence: self.refs.template_from_agent(a.value, self._element(i.element_ref).descriptor.sensitive)
            for i, a in zip(inputs, reported)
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

        for item in interactions:
            if item.action == "verify":
                continue
            var = self._declare(item.element_ref)
            element = self._element(item.element_ref)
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
            return [f"{var}.check()"], f"expect({var}).to_be_checked()"
        if action == "uncheck":
            return [f"{var}.uncheck()"], f"expect({var}).not_to_be_checked()"
        if action == "click":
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
