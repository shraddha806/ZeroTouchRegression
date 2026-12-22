"""Stable chatbot assertions derived from the plan."""

from types import SimpleNamespace

from regression_engine.codegen.chat_checks import chat_check_lines, required_facts


def _case(expected, prompt, steps=()):
    return SimpleNamespace(
        name="Chat factual check",
        expected_results=expected,
        steps=[SimpleNamespace(value=prompt, description="Submit the prompt", expected_result=None), *steps],
    )


def test_required_facts_skip_text_already_in_the_prompt():
    case = _case(
        ["Response identifies Titan as Saturn's largest moon.", "Response states the 1921 Nobel Prize."],
        "Which planet has the most moons and what is its largest moon?",
    )
    facts = required_facts(case)
    assert "Titan" in facts
    assert "1921" in facts


def test_numbered_point_rules_become_script_checks():
    case = _case(
        ["AI response contains exactly four numbered points.", "Each point contains no more than 12 words.",
         "Response contains no introduction or conclusion."],
        "Explain three major benefits of cloud computing using exactly four numbered points.",
    )
    lines = [line for line, _message in chat_check_lines(case)]
    assert any(line.startswith("assert_chat_response(") for line in lines)
    assert any("assert_numbered_points(page, 4, 12, True, True" in line for line in lines)
    assert not any("contains 12" in line or "contains Submit" in line for line in lines)
