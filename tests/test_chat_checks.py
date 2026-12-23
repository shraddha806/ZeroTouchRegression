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


def test_case_checks_ignore_process_words_and_possessives():
    case = _case(
        ["Response identifies Titan as Saturn's largest moon.", "Response is factually accurate and complete."],
        "Which planet has the most moons and what is its largest moon?",
        steps=[SimpleNamespace(
            value=None,
            description="Capture the response",
            expected_result="Prompt is submitted successfully.; Screenshot clearly shows the complete response.; Response time target: < 30 seconds.",
        )],
    )
    facts = required_facts(case)
    assert "Titan" in facts
    assert "Saturn" in facts
    assert "Saturn's" not in facts
    assert "Prompt" not in facts and "Screenshot" not in facts and "30" not in facts


def test_bullet_point_rules_become_script_checks():
    case = _case(
        ["Response contains exactly three bullet points, each ≤15 words, with no intro/conclusion."],
        "Explain the differences using exactly three bullet points. Each bullet point must contain no more than 15 words.",
    )
    lines = [line for line, _message in chat_check_lines(case)]
    assert any("assert_numbered_points(page, 3, 15, True, True" in line for line in lines)
    case = _case(
        ["Response contains exactly three bullet points.", "Each bullet point contains 15 words or fewer.",
         "Response contains no introduction or conclusion."],
        "Explain the differences using exactly three bullet points.",
    )
    lines = [line for line, _message in chat_check_lines(case)]
    assert any("assert_numbered_points(page, 3, 15, True, True" in line for line in lines)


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
