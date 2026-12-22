"""Choose the rule-based generator or the configured script model."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from regression_engine.codegen.model_generator import ModelScriptGenerator
from regression_engine.codegen.script_generator import PlaywrightScriptGenerator
from regression_engine.config import Settings
from regression_engine.models import GenerationResult, RecoveryLink, TestCase, TestCaseResult, TestPlan


def uses_script_model(settings: Settings) -> bool:
    return settings.script_llm_provider is not None or bool(settings.script_llm_model)


async def generate_script(
    settings: Settings,
    plan: TestPlan,
    case: TestCase,
    case_dir: Path,
    execution: TestCaseResult | None = None,
    recovery: RecoveryLink | None = None,
    llm: Any = None,
    llm_name: str = "",
) -> GenerationResult:
    if not uses_script_model(settings):
        return PlaywrightScriptGenerator(settings).generate(plan, case, case_dir, execution, recovery)
    if llm is None:
        from regression_engine.agent.llm_provider import create_script_llm, describe_script_llm

        llm = create_script_llm(settings)
        llm_name = llm_name or describe_script_llm(settings)
    return await ModelScriptGenerator(settings, llm, llm_name=llm_name).generate(
        plan, case, case_dir, execution, recovery=recovery,
    )
