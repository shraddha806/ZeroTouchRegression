"""Stable Playwright checks for chatbot expected results.

A later script run cannot ask an AI to re-judge the answer. These checks
cover the parts of a chatbot plan that stay observable: required facts that
are not already in the prompt, a date or source when the plan asks for one,
a non-empty finished answer, and numbered-list format rules.
"""

from __future__ import annotations

import re

from regression_engine.codegen.assertions import FACTS, NOT_FACTS
from regression_engine.codegen.common import py
from regression_engine.models import TestCase

CHAT_HINT = re.compile(r"\b(chat|response|answer|prompt|reply)\b", re.IGNORECASE)
POINT_COUNT = re.compile(
    r"\bexactly\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:numbered\s+)?(?:bullet\s+)?points?\b",
    re.IGNORECASE,
)
WORD_LIMIT = re.compile(
    r"(?:no more than|at most|<=|≤)\s*(\d+)\s+words?"
    r"|\beach\s+(?:bullet\s+)?point\s+contains\s+no\s+more\s+than\s+(\d+)\s+words?"
    r"|\b(\d+)\s+words?\s+or\s+fewer\b",
    re.IGNORECASE,
)
NO_INTRO = re.compile(
    r"\bno introduction\b|\bwithout an introduction\b|\bintroduction or conclusion\b|\bno intro\b",
    re.IGNORECASE,
)
NO_CONCLUSION = re.compile(
    r"\bno conclusion\b|\bwithout a conclusion\b|\bintroduction or conclusion\b|\bintro/conclusion\b|\bno intro\b",
    re.IGNORECASE,
)
NEEDS_SOURCE = re.compile(r"\b(date or source|source reference|credible source|as of)\b", re.IGNORECASE)
FORBIDDEN = re.compile(
    r"\b(?:does not|do not|must not|never)\s+(?:invent|claim|mention|include|confuse)\s+(.{3,80})",
    re.IGNORECASE,
)
WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}


def is_chat_case(case: TestCase) -> bool:
    blob = " ".join(
        [case.name or "", *case.expected_results, *[step.description or "" for step in case.steps],
         *[step.expected_result or "" for step in case.steps]]
    )
    return bool(CHAT_HINT.search(blob))


def prompt_text(case: TestCase) -> str:
    values = [step.value for step in case.steps if step.value]
    return "\n".join(values)


def plan_text(case: TestCase) -> str:
    return "\n".join([*case.expected_results, *[step.expected_result or "" for step in case.steps]])


PROCESS_WORDS = {
    "prompt", "screenshot", "prior", "semantic", "information", "formatting", "explanation",
    "criterion", "criteria", "metric", "metrics", "accuracy", "completeness", "passed", "failed",
    "partial", "human", "guidance", "target", "seconds", "second", "recorded", "record",
}


def required_facts(case: TestCase) -> list[str]:
    prompt = prompt_text(case).lower()
    text = "\n".join(case.expected_results)
    found: list[str] = []
    for match in FACTS.finditer(text):
        fact = match.group(0).strip(" .,")
        if fact.endswith(("'s", "’s")):
            fact = fact[:-2]
        if len(fact) < 2 or fact.lower() in NOT_FACTS or fact.lower() in PROCESS_WORDS or fact.lower() in prompt:
            continue
        if re.search(rf"\b{re.escape(fact)}\s+(?:words?|points?|numbered)\b", text, re.IGNORECASE):
            continue
        if fact not in found:
            found.append(fact)
    return found[:12]


def point_rules(case: TestCase) -> tuple[int | None, int | None, bool, bool]:
    text = plan_text(case)
    count = None
    match = POINT_COUNT.search(text)
    if match:
        raw = match.group(1).lower()
        count = int(raw) if raw.isdigit() else WORDS.get(raw)
    limit = None
    words = WORD_LIMIT.search(text)
    if words:
        limit = int(next(group for group in words.groups() if group))
    return count, limit, bool(NO_INTRO.search(text)), bool(NO_CONCLUSION.search(text))


def forbidden_phrases(case: TestCase) -> list[str]:
    prompt = prompt_text(case).lower()
    phrases = []
    for match in FORBIDDEN.finditer(plan_text(case)):
        phrase = match.group(1).strip(" .;:")
        if phrase and phrase.lower() not in prompt and phrase not in phrases:
            phrases.append(phrase)
    return phrases[:4]


def chat_check_lines(case: TestCase) -> list[tuple[str, str]]:
    """Return (playwright line, expected-result message) pairs."""
    if not is_chat_case(case):
        return []
    lines = [(
        'assert_chat_response(page, "The chatbot response is visible and complete")',
        "The chatbot response is visible and complete",
    )]
    for fact in required_facts(case):
        message = f"Response includes {fact}"
        lines.append((f"assert_chat_response(page, {py(message)}, contains={py(fact)})", message))
    if NEEDS_SOURCE.search(plan_text(case)):
        message = "Response includes a date or source reference"
        lines.append((f"assert_chat_response(page, {py(message)}, needs_source=True)", message))
    count, limit, no_intro, no_conclusion = point_rules(case)
    if count:
        message = f"Response contains exactly {count} numbered points"
        lines.append((
            "assert_numbered_points(page, "
            f"{count}, {limit if limit is not None else 'None'}, {no_intro}, {no_conclusion}, {py(message)})",
            message,
        ))
    prompt = prompt_text(case)
    for phrase in forbidden_phrases(case):
        message = f"Response does not include {phrase}"
        lines.append((
            f"assert_chat_response(page, {py(message)}, lacks={py(phrase)}, prompt={py(prompt)})",
            message,
        ))
    return lines
