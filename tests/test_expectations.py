"""Scriptable vs AI-judged expected-result classification."""

from regression_engine.codegen.expectations import (
    classify_clauses,
    is_ai_judged,
    is_prompt_in_history,
)


def test_splits_and_classifies_chatbot_timing_as_ai_judged():
    expected = (
        "Prompt text appears in chat history as user message; "
        "AI response begins within 5 seconds; "
        "Response is not truncated or cut off; "
        "Response time is recorded"
    )
    scriptable, judged = classify_clauses(expected)
    assert scriptable == ["Prompt text appears in chat history as user message"]
    assert any("begins within 5 seconds" in c for c in judged)
    assert any("not truncated" in c for c in judged)
    assert any("Response time is recorded" in c for c in judged)
    assert is_prompt_in_history(scriptable[0])


def test_quality_and_complete_response_are_ai_judged():
    assert is_ai_judged("Response is complete and factually accurate")
    assert is_ai_judged("Facts are factually accurate")
    assert is_ai_judged("No hallucinated or contradictory information")
    assert is_ai_judged("All three key facts are present in response")
    assert is_ai_judged("Chat interface is responsive")
    assert is_ai_judged("No login/authentication barrier is present")


def test_factual_ui_clauses_stay_scriptable():
    assert not is_ai_judged('Page title contains "DeepAI" or "Chat"')
    assert not is_ai_judged("Chat message input field is present and enabled")
    assert not is_ai_judged("AI response identifies Neil Armstrong as the first person to walk on the Moon")
    assert not is_ai_judged("AI response identifies Apollo 11 as the mission name")


def test_compound_s3_keeps_only_summary_scriptable_when_present():
    expected = (
        "All three key facts are present in response; "
        "Facts are factually accurate; "
        "Response is coherent and well-structured; "
        "No hallucinated or contradictory information"
    )
    scriptable, judged = classify_clauses(expected)
    assert scriptable == []
    assert len(judged) == 4
