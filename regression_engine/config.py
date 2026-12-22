"""Runtime configuration loaded from environment variables and `.env`."""

from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMProvider(str, Enum):
    BROWSER_USE = "browser_use"
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    GOOGLE = "google"
    AZURE_OPENAI = "azure_openai"
    OLLAMA = "ollama"


class BrowserType(str, Enum):
    CHROMIUM = "chromium"
    FIREFOX = "firefox"
    WEBKIT = "webkit"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # LLM
    llm_provider: LLMProvider = Field(LLMProvider.BROWSER_USE, alias="ZTR_LLM_PROVIDER")
    llm_model: str = Field("bu-4.0", alias="ZTR_LLM_MODEL")
    llm_temperature: float | None = Field(None, alias="ZTR_LLM_TEMPERATURE")
    llm_reasoning: str | None = Field(None, alias="ZTR_LLM_REASONING")
    llm_base_url: str | None = Field(None, alias="ZTR_LLM_BASE_URL")
    # generate --model only. Blank means script generation uses ZTR_LLM_PROVIDER / ZTR_LLM_MODEL.
    script_llm_provider: LLMProvider | None = Field(None, alias="ZTR_SCRIPT_LLM_PROVIDER")
    script_llm_model: str | None = Field(None, alias="ZTR_SCRIPT_LLM_MODEL")

    browser_use_api_key: str | None = Field(None, alias="BROWSER_USE_API_KEY")
    openai_api_key: str | None = Field(None, alias="OPENAI_API_KEY")
    anthropic_api_key: str | None = Field(None, alias="ANTHROPIC_API_KEY")
    google_api_key: str | None = Field(None, alias="GOOGLE_API_KEY")
    azure_openai_api_key: str | None = Field(None, alias="AZURE_OPENAI_API_KEY")
    azure_openai_endpoint: str | None = Field(None, alias="AZURE_OPENAI_ENDPOINT")
    azure_openai_api_version: str = Field("2024-10-21", alias="AZURE_OPENAI_API_VERSION")
    ollama_base_url: str = Field("http://localhost:11434", alias="OLLAMA_BASE_URL")

    # Browser
    browser: BrowserType = Field(BrowserType.CHROMIUM, alias="ZTR_BROWSER")
    browser_channel: str | None = Field(None, alias="ZTR_BROWSER_CHANNEL")
    headless: bool = Field(True, alias="ZTR_HEADLESS")
    viewport_width: int = Field(1366, alias="ZTR_VIEWPORT_WIDTH")
    viewport_height: int = Field(768, alias="ZTR_VIEWPORT_HEIGHT")
    default_timeout_ms: int = Field(15000, alias="ZTR_DEFAULT_TIMEOUT_MS")
    navigation_timeout_ms: int = Field(30000, alias="ZTR_NAVIGATION_TIMEOUT_MS")
    base_url: str | None = Field(None, alias="ZTR_BASE_URL")
    allowed_domains_extra: str = Field("", alias="ZTR_ALLOWED_DOMAINS")

    # Execution limits
    max_agent_steps: int = Field(15, alias="ZTR_MAX_AGENT_STEPS")
    step_timeout_s: int = Field(240, alias="ZTR_STEP_TIMEOUT_S")
    test_case_timeout_s: int = Field(1800, alias="ZTR_TEST_CASE_TIMEOUT_S")
    continue_on_failure: bool = Field(False, alias="ZTR_CONTINUE_ON_FAILURE")
    # Re-run Browser Use when an AI execution fails. A case that still fails after the last attempt stays failed.
    ai_max_attempts: int = Field(5, ge=1, le=10, alias="ZTR_AI_MAX_ATTEMPTS")

    # Failure analysis and self-healing of failed scripts
    auto_recovery: bool = Field(True, alias="ZTR_AUTO_RECOVERY")
    max_recovery_attempts: int = Field(5, ge=1, le=10, alias="ZTR_MAX_RECOVERY_ATTEMPTS")

    # DOM capture and locators
    dom_snapshots: bool = Field(True, alias="ZTR_DOM_SNAPSHOTS")
    dom_max_elements: int = Field(300, alias="ZTR_DOM_MAX_ELEMENTS")

    # Playwright execution of generated scripts
    script_timeout_s: int = Field(600, alias="ZTR_SCRIPT_TIMEOUT_S")
    script_auto_approve: bool = Field(True, alias="ZTR_SCRIPT_AUTO_APPROVE")
    script_trace: bool = Field(True, alias="ZTR_SCRIPT_TRACE")
    script_preflight: bool = Field(True, alias="ZTR_SCRIPT_PREFLIGHT")

    # Input
    test_plans_dir: Path = Field(Path("test_plans"), alias="ZTR_TEST_PLANS_DIR")

    # Output
    output_dir: Path = Field(Path("output"), alias="ZTR_OUTPUT_DIR")
    log_level: str = Field("INFO", alias="ZTR_LOG_LEVEL")

    @field_validator(
        "llm_temperature", "llm_reasoning", "llm_base_url", "browser_channel", "base_url",
        "script_llm_provider", "script_llm_model",
        "browser_use_api_key", "openai_api_key", "anthropic_api_key", "google_api_key", "azure_openai_api_key", "azure_openai_endpoint",
        mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, value: Any) -> Any:
        return None if isinstance(value, str) and not value.strip() else value

    @property
    def allowed_domains(self) -> list[str]:
        return [d.strip() for d in self.allowed_domains_extra.split(",") if d.strip()]

    @property
    def runs_dir(self) -> Path:
        return self.output_dir / "runs"

    @property
    def scripts_dir(self) -> Path:
        return self.output_dir / "generated_scripts"

    @property
    def script_runs_dir(self) -> Path:
        return self.output_dir / "script_runs"

    @property
    def recovery_dir(self) -> Path:
        return self.output_dir / "recovery"

    @property
    def reports_dir(self) -> Path:
        return self.output_dir / "reports"

    @property
    def pipeline_dir(self) -> Path:
        return self.output_dir / "pipeline"

    @property
    def history_dir(self) -> Path:
        return self.output_dir / "history"

    def ensure_output_dirs(self) -> None:
        for path in (self.runs_dir, self.scripts_dir, self.script_runs_dir, self.recovery_dir, self.reports_dir,
                     self.pipeline_dir, self.history_dir):
            path.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
