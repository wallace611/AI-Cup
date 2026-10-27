"""Typed access to config/settings.yaml."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from dplan.paths import SETTINGS_PATH


class GeminiSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backend: Literal["vertex", "api_key"] = "vertex"
    project: str | None = None
    location: str = "global"


class OpenAISettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Azure OpenAI resource, e.g. https://<name>.openai.azure.com/ ; null for the OpenAI API.
    endpoint: str | None = None
    api_version: str = "2024-12-01-preview"
    # null: a non-reasoning model. A reasoning model (gpt-5, o-series) needs an effort, and
    # llm.temperature null because it rejects a temperature.
    reasoning_effort: Literal["minimal", "low", "medium", "high"] | None = None


class LLMSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["gemini", "openai"] = "gemini"
    model: str | None = None

    # Sampling temperature of every call. 0 makes answers repeatable (CLAUDE.md §7); null sends
    # none, for models that reject the parameter (they then use their own default).
    temperature: float | None = Field(default=0.0, ge=0.0, le=2.0)
    # Tokens the model may spend reasoning before it answers, per stage (market_view,
    # inferences, decision). A stage not listed answers without thinking.
    # Tokens the model may spend reasoning before it answers, per stage (review). A stage not
    # listed answers without thinking.
    thinking_budget: dict[str, int] = {}
    gemini: GeminiSettings = GeminiSettings()
    openai: OpenAISettings = OpenAISettings()


class NewsSettings(BaseModel):
    """The teammates' news and Observation API (dplan.news)."""

    model_config = ConfigDict(extra="forbid")

    api_url: str = "https://ai-cup-news-api-ei7y5tclaa-de.a.run.app"


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    team_id: str
    llm: LLMSettings = LLMSettings()
    news: NewsSettings = NewsSettings()


def load_settings(path: Path = SETTINGS_PATH) -> Settings:
    with path.open(encoding="utf-8") as f:
        return Settings.model_validate(yaml.safe_load(f))
