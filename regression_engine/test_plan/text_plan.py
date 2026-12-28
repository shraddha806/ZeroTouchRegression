"""Zero Touch test plans exported as text (markdown-style `.txt` / `.md`).

The text is converted into the same raw structure as a JSON plan, which the
normalizer then reads. Nothing is generated: every step, validation and
expected result is taken verbatim from the file.

Recognized layout (as exported by Zero Touch):

    # <plan name>
    OBJECTIVE: ...                      -> description
    BASE_URL: https://...               -> application URL (also **BASE_URL:**)
    Username: / Password:               -> plan test data (password is treated as sensitive)
    ## GLOBAL PRECONDITIONS  (bullets)  -> preconditions
    ## ASSUMPTIONS & QUESTIONS FOR HUMAN -> metadata.open_questions (reported as warnings)
    ### TEST CASE <id>: <name>          (also **TEST CASE ...** or plain TEST CASE ...)
        **Preconditions:** (bullets)      (plain `Preconditions:` is also read)
        **Test Data:** (bullets)          -> metadata.test_data_notes
        **Expected Result (high level):** (bullets) -> test case expected results
        **STEP <n>: <title>**            (plain `STEP <n>: <title>` is also read)
            **Steps:** (numbered list)    -> step description (title + the list, verbatim)
            **Validations:** (bullets)    -> step expected result
            **Failure Conditions:** / **On Failure:** -> step metadata
        The same step sections may sit inside a fenced code block, with or
        without the bold markers (`Steps:` as well as `**Steps:**`).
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
    r"^(?:#{1,3}\s+)?(?:\*\*)?TEST CASE\s+([^\s:]+)\s*:\s*(.+?)(?:\*\*)?\s*$",
    re.MULTILINE,
)
STEP_HEADING = re.compile(r"^(?:\*\*)?STEP\s+(\d+)\s*:\s*(.+?)(?:\*\*)?\s*$", re.MULTILINE)
LABEL = re.compile(r"^\*\*([^*]+?):\*\*\s*$")
PLAIN_LABEL = re.compile(
    r"^(Preconditions|Test Data|Expected Result(?:\s*\([^)]*\))?|Steps|Validations|"
    r"Failure Conditions|On Failure)\s*:\s*$",
    re.IGNORECASE,
)
FENCE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)
SECTION = re.compile(r"^##\s+(?!#)(.+?)\s*$", re.MULTILINE)
LABEL_NAMES = {
    "preconditions": "Preconditions",
    "test data": "Test Data",
    "steps": "Steps",
    "validations": "Validations",
    "failure conditions": "Failure Conditions",
    "on failure": "On Failure",
}
REPORT_STEP = re.compile(r"summary report|generate .*report|record test case result", re.IGNORECASE)
ITEM = re.compile(r"^\s*(?:[-*]|\d+\.)\s+(.*\S)\s*$")
CREDENTIAL = re.compile(
    r"^\*{0,2}(Username|User Name|Email Address|Email|Password|Passwd)\*{0,2}\s*:\*{0,2}\s*(\S.*?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
CREDENTIAL_KEYS = {
    "username": "Username",
    "user name": "Username",
    "email address": "Email",
    "email": "Email",
    "password": "Password",
    "passwd": "Password",
}


class TextPlanError(ValueError):
    pass


def looks_like_text_plan(text: str) -> bool:
    return bool(CASE_HEADING.search(text))


def parse_text_plan(text: str, source_name: str) -> tuple[dict[str, Any], list[ValidationIssue]]:
    text = text.replace("\r\n", "\n")
    cases = list(CASE_HEADING.finditer(text))
    if not cases:
        raise TextPlanError("No 'TEST CASE <id>: <name>' sections found; this text layout is not supported.")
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
    credentials = _credentials(text[:cases[0].start()])
    if credentials:
        raw["test_data"] = credentials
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
        parts = _labels(_step_source(body[match.end():end]))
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


def _step_source(block: str) -> str:
    """Prefer the fenced step body when the plan wraps Steps/Validations in a code block."""
    chunks = [chunk.strip("\n") for chunk in FENCE.findall(block) if chunk.strip()]
    return "\n".join(chunks) if chunks else block


def _labels(block: str) -> dict[str, list[str]]:
    """`**Label:**` or a plain step label, followed by list items -> {label: [items]}."""
    found: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in block.splitlines():
        stripped = line.strip()
        label = LABEL.match(stripped) or PLAIN_LABEL.match(stripped)
        if label:
            name = label.group(1).strip()
            current = found.setdefault(LABEL_NAMES.get(name.lower(), name), [])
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
    return {m.group(1).strip().upper().rstrip(":").strip(): text[m.end():heads[i + 1].start() if i + 1 < len(heads) else len(text)]
            for i, m in enumerate(heads)}


def _items(block: str) -> list[str]:
    return [_clean(m.group(1)) for line in block.splitlines() if (m := ITEM.match(line))]


def _clean(value: str) -> str:
    return re.sub(r"\*\*(.+?)\*\*", r"\1", value).strip()


def _credentials(header: str) -> dict[str, str]:
    """Login values written above the first test case, such as Username and Password."""
    found: dict[str, str] = {}
    for match in CREDENTIAL.finditer(header):
        key = CREDENTIAL_KEYS[match.group(1).casefold()]
        found[key] = match.group(2).strip().strip("*").strip()
    return found
