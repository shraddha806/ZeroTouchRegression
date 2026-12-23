"""Zero Touch test plans exported as text (markdown-style `.txt` / `.md`).

The text is converted into the same raw structure as a JSON plan, which the
normalizer then reads. Nothing is generated: every step, validation and
expected result is taken verbatim from the file.

Recognized layout (as exported by Zero Touch):

    # <plan name>
    OBJECTIVE: ...                      -> description
    BASE_URL: https://...               -> application URL (also **BASE_URL:**)
    ## GLOBAL PRECONDITIONS  (bullets)  -> preconditions
    ## ASSUMPTIONS & QUESTIONS FOR HUMAN -> metadata.open_questions (reported as warnings)
    ### TEST CASE <id>: <name>
        **Preconditions:** (bullets)
        **Test Data:** (bullets)          -> metadata.test_data_notes
        **Expected Result (high level):** (bullets) -> test case expected results
        **STEP <n>: <title>**
            **Steps:** (numbered list)    -> step description (title + the list, verbatim)
            **Validations:** (bullets)    -> step expected result
            **Failure Conditions:** / **On Failure:** -> step metadata
    | **Test Plan ID** | <id> |         -> plan id

A STEP that only compiles the execution report ("... Summary Report") is not a
browser action: it is kept in the plan metadata, not executed, and reported
as a warning; the engine's own report covers it. Other sections (evidence
capture, stop conditions, report template, user story) are kept in metadata.
"""

import re
from typing import Any

from regression_engine.models import Severity, ValidationIssue

CASE_HEADING = re.compile(
    r"^(?:###\s+TEST CASE|\*\*TEST CASE)\s+([^\s:]+)\s*:\s*(.+?)(?:\*\*)?\s*$",
    re.MULTILINE,
)
STEP_HEADING = re.compile(r"^\*\*STEP\s+(\d+)\s*:\s*(.+?)\*\*\s*$", re.MULTILINE)
LABEL = re.compile(r"^\*\*([^*]+?):\*\*\s*$")
SECTION = re.compile(r"^##\s+(?!#)(.+?)\s*$", re.MULTILINE)
REPORT_STEP = re.compile(r"summary report|generate .*report|record test case result", re.IGNORECASE)
ITEM = re.compile(r"^\s*(?:[-*]|\d+\.)\s+(.*\S)\s*$")


class TextPlanError(ValueError):
    pass


def looks_like_text_plan(text: str) -> bool:
    return bool(CASE_HEADING.search(text))


def parse_text_plan(text: str, source_name: str) -> tuple[dict[str, Any], list[ValidationIssue]]:
    text = text.replace("\r\n", "\n")
    cases = list(CASE_HEADING.finditer(text))
    if not cases:
        raise TextPlanError("No '### TEST CASE <id>: <name>' sections found; this text layout is not supported.")
    warnings: list[ValidationIssue] = []

    title = re.search(r"^#\s+(.+?)\s*$", text, re.MULTILINE)
    plan_id = re.search(r"^\|\s*\*\*Test Plan ID\*\*\s*\|\s*([^|]+?)\s*\|", text, re.MULTILINE)
    base_url = re.search(r"^\*{0,2}BASE_URL:\*{0,2}\s*(\S+)", text, re.MULTILINE)
    objective = re.search(r"^OBJECTIVE:\s*\n?(.+?)(?:\n\s*\n|$)", text, re.MULTILINE | re.DOTALL)
    sections = _sections(text)

    raw: dict[str, Any] = {
        "plan_id": plan_id.group(1) if plan_id else source_name,
        "name": title.group(1) if title else source_name,
        "description": " ".join(objective.group(1).split()) if objective else None,
        "base_url": base_url.group(1) if base_url else None,
        "preconditions": _items(sections.get("GLOBAL PRECONDITIONS", "")),
        "test_cases": [],
        "source_format": "zero_touch_text",
    }
    questions = _items(sections.get("ASSUMPTIONS & QUESTIONS FOR HUMAN", ""))
    if questions:
        raw["open_questions"] = questions
        warnings.append(ValidationIssue(
            severity=Severity.WARNING, path="open_questions",
            message=f"The plan lists {len(questions)} open question(s) for a human; they are not answered by the engine.",
        ))
    for name in ("GLOBAL EVIDENCE CAPTURE", "CRITICAL STOP CONDITIONS", "EVIDENCE CAPTURE CHECKLIST"):
        if sections.get(name):
            raw[name.lower().replace(" ", "_")] = _items(sections[name])

    reporting = []
    for index, match in enumerate(cases):
        end = cases[index + 1].start() if index + 1 < len(cases) else len(text)
        body = text[match.end():end]
        next_section = SECTION.search(body)
        if next_section:
            body = body[:next_section.start()]
        case, excluded = _case(match.group(1), match.group(2), body)
        raw["test_cases"].append(case)
        for step in excluded:
            reporting.append({"test_case": case["id"], **step})
            warnings.append(ValidationIssue(
                severity=Severity.WARNING, path=f"test_cases[{case['id']}].steps",
                message=f"STEP {step['number']} '{step['title']}' only compiles the report; it is not executed in the "
                        "browser (the engine's report covers it).",
            ))
    if reporting:
        raw["reporting_instructions"] = reporting
    return raw, warnings


def _case(case_id: str, name: str, body: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    steps_at = list(STEP_HEADING.finditer(body))
    head = body[:steps_at[0].start()] if steps_at else body
    labels = _labels(head)
    case: dict[str, Any] = {
        "id": case_id,
        "title": name,
        "preconditions": labels.get("Preconditions", []),
        "expected_results": next((v for k, v in labels.items() if k.startswith("Expected Result")), []),
        "steps": [],
    }
    if labels.get("Test Data"):
        case["test_data_notes"] = labels["Test Data"]
    excluded = []
    for index, match in enumerate(steps_at):
        end = steps_at[index + 1].start() if index + 1 < len(steps_at) else len(body)
        number, title = match.group(1), match.group(2).strip()
        parts = _labels(body[match.end():end])
        if REPORT_STEP.search(title):
            excluded.append({"number": number, "title": title, "steps": parts.get("Steps", [])})
            continue
        lines = [title] + [f"{i}. {s}" for i, s in enumerate(parts.get("Steps", []), 1)]
        step: dict[str, Any] = {"id": f"S{number}", "description": "\n".join(lines)}
        if parts.get("Validations"):
            step["expected_result"] = "; ".join(parts["Validations"])
        if parts.get("Failure Conditions"):
            step["failure_conditions"] = parts["Failure Conditions"]
        if parts.get("On Failure"):
            step["on_failure"] = parts["On Failure"]
        case["steps"].append(step)
    return case, excluded


def _labels(block: str) -> dict[str, list[str]]:
    """`**Label:**` followed by list items -> {label: [items]} (nested items stay with their parent)."""
    found: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in block.splitlines():
        label = LABEL.match(line.strip())
        if label:
            current = found.setdefault(label.group(1).strip(), [])
            continue
        if current is None or line.strip() in ("", "---"):
            continue
        item = ITEM.match(line)
        if item and not line.startswith(("   ", "\t")):
            current.append(_clean(item.group(1)))
        elif current:
            current[-1] += " " + _clean(item.group(1) if item else line.strip())
    return found


def _sections(text: str) -> dict[str, str]:
    heads = list(SECTION.finditer(text))
    return {m.group(1).strip().upper(): text[m.end():heads[i + 1].start() if i + 1 < len(heads) else len(text)]
            for i, m in enumerate(heads)}


def _items(block: str) -> list[str]:
    return [_clean(m.group(1)) for line in block.splitlines() if (m := ITEM.match(line))]


def _clean(value: str) -> str:
    return re.sub(r"\*\*(.+?)\*\*", r"\1", value).strip()
