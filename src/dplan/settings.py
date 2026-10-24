"""Typed access to config/settings.yaml."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict

from dplan.paths import SETTINGS_PATH


class GeminiSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backend: Literal["vertex", "api_key"] = "vertex"
    project: str | None = None
    location: str = "global"


class LLMSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["gemini"] = "gemini"
    model: str | None = None
    # Tokens the model may spend reasoning before it answers, per stage (review). A stage not
    # listed answers without thinking.
    thinking_budget: dict[str, int] = {}
    gemini: GeminiSettings = GeminiSettings()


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
