"""Configurable LLM provider factory.

Builds the chat model used by Browser Use, the failure analyzer and the
recovery engine from `ZTR_LLM_PROVIDER` / `ZTR_LLM_MODEL`, so switching
between Browser Use's own models (the gateway, `BROWSER_USE_API_KEY`),
OpenAI, Anthropic, Google, Azure OpenAI and Ollama is a config change with no
code edits. `ZTR_LLM_BASE_URL` points the OpenAI provider at any
OpenAI-compatible server.

`ZTR_SCRIPT_LLM_PROVIDER` / `ZTR_SCRIPT_LLM_MODEL` select the model used only
by `generate --model`. When they are blank, script generation uses the same
model as the browser agent.
"""

import os
from typing import Any

from regression_engine.config import LLMProvider, Settings


class LLMConfigurationError(ValueError):
    pass


def _require(value: str | None, env_name: str, provider: LLMProvider, setting: str = "ZTR_LLM_PROVIDER") -> str:
    if not value:
        raise LLMConfigurationError(f"{env_name} is required for {setting}={provider.value}; set it in .env.")
    return value


def create_llm(
    settings: Settings,
    *,
    provider: LLMProvider | None = None,
    model: str | None = None,
    provider_setting: str = "ZTR_LLM_PROVIDER",
    model_setting: str = "ZTR_LLM_MODEL",
) -> Any:
    """Return a Browser Use compatible chat model for the configured provider."""
    from browser_use import ChatAnthropic, ChatGoogle, ChatOpenAI

    provider = provider or settings.llm_provider
    model = model or settings.llm_model
    if not model:
        raise LLMConfigurationError(f"{model_setting} is not set.")

    if provider == LLMProvider.BROWSER_USE:
        from browser_use import ChatBrowserUse

        api_key = _require(settings.browser_use_api_key, "BROWSER_USE_API_KEY", provider, provider_setting)
        try:
            llm = ChatBrowserUse(model, api_key=api_key)
        except ValueError as exc:  # e.g. a 0.x model name such as bu-2-0
            raise LLMConfigurationError(str(exc)) from None
        # free GET of the gateway's model list: a rejected key or unknown model fails before any browser starts
        problem = llm.preflight()
        if problem:
            raise LLMConfigurationError(problem)
        return llm

    if provider == LLMProvider.OPENAI:
        api_key = settings.openai_api_key
        if not settings.llm_base_url:
            api_key = _require(api_key, "OPENAI_API_KEY", provider, provider_setting)
        return ChatOpenAI(
            model,
            api_key=api_key or "not-needed",
            base_url=settings.llm_base_url,
            temperature=settings.llm_temperature,
        )

    if provider == LLMProvider.ANTHROPIC:
        return ChatAnthropic(model, api_key=_require(settings.anthropic_api_key, "ANTHROPIC_API_KEY", provider, provider_setting))

    if provider == LLMProvider.GOOGLE:
        return ChatGoogle(model, api_key=_require(settings.google_api_key, "GOOGLE_API_KEY", provider, provider_setting))

    if provider == LLMProvider.AZURE_OPENAI:
        # Pydantic AI's Azure provider reads these environment variables; ZTR_LLM_MODEL is the deployment name.
        os.environ["AZURE_OPENAI_API_KEY"] = _require(settings.azure_openai_api_key, "AZURE_OPENAI_API_KEY", provider, provider_setting)
        os.environ["AZURE_OPENAI_ENDPOINT"] = _require(settings.azure_openai_endpoint, "AZURE_OPENAI_ENDPOINT", provider, provider_setting)
        os.environ.setdefault("OPENAI_API_VERSION", settings.azure_openai_api_version)
        return f"azure:{model}"

    if provider == LLMProvider.OLLAMA:
        return ChatOpenAI(
            model,
            api_key="ollama",
            base_url=settings.ollama_base_url.rstrip("/") + "/v1",
            temperature=settings.llm_temperature,
        )

    raise LLMConfigurationError(f"Unsupported LLM provider: {provider}")


def script_llm_choice(settings: Settings) -> tuple[LLMProvider, str]:
    """Provider and model used by generate --model."""
    provider, model = settings.script_llm_provider, settings.script_llm_model
    if provider is None and model is None:
        return settings.llm_provider, settings.llm_model
    if provider is None or not model:
        raise LLMConfigurationError(
            "Set both ZTR_SCRIPT_LLM_PROVIDER and ZTR_SCRIPT_LLM_MODEL, or leave both blank to use the browser model."
        )
    return provider, model


def create_script_llm(settings: Settings) -> Any:
    """Chat model used only for Playwright script generation."""
    provider, model = script_llm_choice(settings)
    return create_llm(
        settings,
        provider=provider,
        model=model,
        provider_setting="ZTR_SCRIPT_LLM_PROVIDER",
        model_setting="ZTR_SCRIPT_LLM_MODEL",
    )


def describe_llm(settings: Settings) -> str:
    return f"{settings.llm_provider.value}:{settings.llm_model}"


def describe_script_llm(settings: Settings) -> str:
    provider, model = script_llm_choice(settings)
    return f"{provider.value}:{model}"
