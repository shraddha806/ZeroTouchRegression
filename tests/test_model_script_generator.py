"""Validation of model-written Playwright step bodies."""

from types import SimpleNamespace

import pytest

from regression_engine.agent.llm_provider import LLMConfigurationError, script_llm_choice
from regression_engine.codegen.common import GenerationError
from regression_engine.codegen.model_generator import ModelScriptDraft, ModelStepDraft, validate_draft
from regression_engine.config import LLMProvider, Settings


def _evidence(step_ids=("S1",), expected=("Chat input is visible",)):
    steps = [
        SimpleNamespace(result=SimpleNamespace(step_id=step_id), plan_step=SimpleNamespace(expected_result="x"))
        for step_id in step_ids
    ]
    return SimpleNamespace(setup_steps=[], steps=steps, case=SimpleNamespace(expected_results=list(expected)))


def test_accepts_safe_playwright_lines():
    draft = ModelScriptDraft(steps=[
        ModelStepDraft(step_id="S1", lines=[
            'field = page.get_by_role("textbox", name="Message AI Chat...")',
            "field.click()",
            'expect(field, "Chat input is visible").to_be_enabled()',
        ]),
        ModelStepDraft(step_id="EXPECTED", lines=[
            'expect(page.locator("body"), "Chat input is visible").to_contain_text("Chat")',
        ]),
    ])
    validate_draft(draft, _evidence())


def test_prompt_text_may_contain_the_word_from():
    draft = ModelScriptDraft(steps=[
        ModelStepDraft(step_id="S1", lines=[
            'prompt = "How many employees work from the office?"',
            'field = page.get_by_role("textbox")',
            "field.fill(prompt)",
            'expect(field, "prompt entered").to_have_value(prompt)',
        ]),
    ])
    validate_draft(draft, _evidence(expected=()))


def test_rejects_missing_step_and_forbidden_code():
    draft = ModelScriptDraft(steps=[
        ModelStepDraft(step_id="S1", lines=["import os"]),
    ])
    with pytest.raises(GenerationError):
        validate_draft(draft, _evidence())

    draft = ModelScriptDraft(steps=[
        ModelStepDraft(step_id="EXPECTED", lines=['expect(page).to_have_title("Chat")']),
    ])
    with pytest.raises(GenerationError, match="missing"):
        validate_draft(draft, _evidence())


def test_script_generation_can_use_a_separate_model(monkeypatch):
    for name in ("ZTR_LLM_PROVIDER", "ZTR_LLM_MODEL", "ZTR_SCRIPT_LLM_PROVIDER", "ZTR_SCRIPT_LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(
        _env_file=None,
        ZTR_LLM_PROVIDER="browser_use",
        ZTR_LLM_MODEL="bu-4.0",
        ZTR_SCRIPT_LLM_PROVIDER="anthropic",
        ZTR_SCRIPT_LLM_MODEL="claude-sonnet-5-5",
    )
    assert script_llm_choice(settings) == (LLMProvider.ANTHROPIC, "claude-sonnet-5-5")
    assert settings.llm_model == "bu-4.0"

    fallback = Settings(_env_file=None, ZTR_LLM_PROVIDER="browser_use", ZTR_LLM_MODEL="bu-4.0")
    assert script_llm_choice(fallback) == (LLMProvider.BROWSER_USE, "bu-4.0")

    incomplete = Settings(_env_file=None, ZTR_SCRIPT_LLM_MODEL="claude-sonnet-5-5")
    with pytest.raises(LLMConfigurationError, match="ZTR_SCRIPT_LLM_PROVIDER"):
        script_llm_choice(incomplete)


def test_rejects_variable_used_before_assignment_in_the_same_step():
    draft = ModelScriptDraft(steps=[
        ModelStepDraft(step_id="S1", lines=['expect(page.locator("body")).to_be_visible()']),
        ModelStepDraft(step_id="EXPECTED", lines=["chat_input.fill('hello')"]),
    ])
    with pytest.raises(GenerationError, match="before it is assigned"):
        validate_draft(draft, _evidence())
