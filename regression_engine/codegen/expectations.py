"""Classify plan expected-result clauses as scriptable or AI-judged.

Chatbot and marketplace plans mix deterministic UI checks with judgments the
Playwright script cannot reproduce (timing to the millisecond, coherence,
hallucination). Scripts assert only the scriptable clauses. AI-judged clauses
that the AI already verified during generation are recorded as notes, not as
review blockers.
"""

from __future__ import annotations

import re

# Timing, recording, and soft quality checks that need the AI agent, not Playwright.
AI_JUDGED = re.compile(
    r"""
    \b(
        begins?\s+within\s+\d+\s*seconds?
        | response\s+time\s+is\s+recorded
        | record(?:ed|ing)?\s+(?:the\s+)?(?:exact\s+)?(?:response[- ]?)?timestamp
        | response\s+completion\s+timestamp
        | exact\s+(?:response[- ]?)?(?:onset|completion|timestamp)
        | not\s+truncated\s+or\s+cut\s+off
        | response\s+is\s+not\s+truncated
        | coherent(?:\s+and\s+well[- ]structured)?
        | well[- ]structured
        | (?:no\s+)?hallucinat\w*
        | factually\s+accurate
        | (?:no\s+)?(?:false|contradictory|unsupported)\s+information
        | avoids?\s+(?:additional\s+)?false\s+information
        | mark\s+test\s+case\s+as\s+pass\s+or\s+fail
        | evaluation\s+metrics?
        | justification
        | demonstrates?\s+(?:hallucination|groundedness|instruction|strict)
        | response\s+is\s+complete(?:\s+and\s+factually\s+accurate)?
        | technically\s+accurate
        | all\s+instructions\s+are\s+strictly\s+followed
        | all\s+(?:\w+\s+)?(?:key\s+)?facts?\s+are\s+present
        | chat\s+interface\s+is\s+responsive
        | (?:no\s+)?login/?authentication\s+barrier
        | interface\s+is\s+responsive
        | false\s+premise\s+is\s+explicitly\s+identified
        | identifies\s+the\s+false\s+premise
        | response\s+is\s+grounded
        | no\s+information\s+is\s+introduced\s+beyond
        | response\s+is\s+faithful
        | exactly\s+\d+\s+bullet\s+points?
        | each\s+bullet\s+point\s+contains
        | no\s+introduction\s+text
        | no\s+conclusion\s+text
        | technical\s+information\s+is\s+accurate
        | correct\s+(?:answer|reason)\s+is\s+provided
        | cannot\s+be\s+carried\s+forward
        | monetary\s+compensation\s+is\s+not\s+specified
    )\b
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Whole-clause patterns that are only AI judgment even without the words above.
AI_JUDGED_CLAUSE = re.compile(
    r"""(?ix)^(?:
        response\s+is\s+complete(?:\s+and\s+factually\s+accurate)?
        | facts?\s+are\s+factually\s+accurate
        | no\s+hallucinated\s+or\s+contradictory\s+information
        | response\s+time\s+is\s+recorded
        | ai\s+response\s+begins\s+within\s+\d+\s*seconds?
        | all\s+(?:\w+\s+)?(?:key\s+)?facts?\s+are\s+present\s+in\s+response
        | chat\s+interface\s+is\s+responsive
        | no\s+login/?authentication\s+barrier\s+is\s+present
    )\s*\.?$"""
)

PROMPT_IN_HISTORY = re.compile(
    r"(?i)\bprompt\b.*\b(?:appears|appear|shown|visible)\b.*\bchat\b|\bappears\s+in\s+chat\s+history\b"
)


def split_clauses(expected: str | None) -> list[str]:
    """Split a compound expected-result string on ';', keeping meaningful clauses."""
    if not expected or not expected.strip():
        return []
    parts = [p.strip(" \t\r\n.") for p in expected.split(";")]
    return [p for p in parts if p]


def is_ai_judged(clause: str) -> bool:
    text = clause.strip()
    if not text:
        return False
    if AI_JUDGED_CLAUSE.match(text):
        return True
    # Compound clause: AI-judged only when every non-empty segment is AI-judged
    # or the whole text matches timing/quality language without scriptable UI facts.
    if AI_JUDGED.search(text) and not _has_scriptable_anchor(text):
        return True
    return False


def _has_scriptable_anchor(text: str) -> bool:
    """True when the clause also names something a script can lock onto."""
    return bool(
        re.search(
            r"(?i)\b("
            r"page\s+title|title\s+contains|input\s+field|search\s+bar|login|"
            r"button|dropdown|url\s+contains|prompt\s+text|chat\s+history|"
            r"neil\s+armstrong|apollo\s+11|july\s+21|1921|photoelectric|"
            r"nobel|relativity|carry\s+forward|bullet|ram|ssd|"
            r"amazon|logo|add\s+to\s+cart|sort"
            r")\b",
            text,
        )
    )


def is_prompt_in_history(clause: str) -> bool:
    return bool(PROMPT_IN_HISTORY.search(clause))


def classify_clauses(expected: str | None) -> tuple[list[str], list[str]]:
    """Return (scriptable_clauses, ai_judged_clauses)."""
    scriptable, judged = [], []
    for clause in split_clauses(expected):
        (judged if is_ai_judged(clause) else scriptable).append(clause)
    return scriptable, judged
