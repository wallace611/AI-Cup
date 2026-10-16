"""LLM layer: Gemini client against a stub SDK, the fake client, settings and prompts.

The live test only runs with DPLAN_LIVE_LLM=1 and a configured config/settings.yaml.
"""

import os
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import errors
from pydantic import BaseModel

from dplan.llm import LLMConfigError, LLMError, LLMResponseError, make_client
from dplan.llm.fake import FakeLLMClient
from dplan.llm.gemini import GeminiClient
from dplan.prompts import PromptError, render_prompt
from dplan.settings import GeminiSettings, LLMSettings, load_settings


class Answer(BaseModel):
    ok: bool
    value: int


def response(text: str | None, *, prompt: int = 120, out: int = 30, thoughts: int | None = 50):
    usage = SimpleNamespace(
        prompt_token_count=prompt, candidates_token_count=out, thoughts_token_count=thoughts
    )
    return SimpleNamespace(
        text=text,
        usage_metadata=usage,
        model_version="gemini-test-001",
        candidates=[SimpleNamespace(finish_reason="STOP")],
    )


class StubModels:
    """Stands in for genai.Client().models: returns or raises queued items."""

    def __init__(self, *items: Any) -> None:
        self.items = list(items)
        self.calls: list[dict[str, Any]] = []

    def generate_content(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def gemini(*items: Any, **kwargs: Any) -> tuple[GeminiClient, StubModels, list[float]]:
    models = StubModels(*items)
    sleeps: list[float] = []
    client = GeminiClient(
        "gemini-test", SimpleNamespace(models=models), sleep=sleeps.append, **kwargs
    )
    return client, models, sleeps


def server_error(code: int) -> errors.APIError:
    cls = errors.ServerError if code >= 500 else errors.ClientError
    return cls(code, {"error": {"code": code, "message": "x", "status": "X"}})


# --- GeminiClient ------------------------------------------------------------------------------


def test_structured_call_parses_output_and_counts_tokens() -> None:
    client, models, _ = gemini(response('{"ok": true, "value": 7}'))
    result = client.generate_structured("hello", Answer)
    assert result.output == Answer(ok=True, value=7)
    assert (result.input_tokens, result.output_tokens) == (120, 80)  # thinking counts as output
    assert (result.provider, result.model_version) == ("google", "gemini-test-001")


def test_request_uses_temperature_zero_and_the_json_schema() -> None:
    client, models, _ = gemini(response('{"ok": true, "value": 7}'))
    client.generate_structured("hello", Answer)
    config = models.calls[0]["config"]
    assert config.temperature == 0
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == Answer.model_json_schema()
    assert models.calls[0]["contents"] == "hello"


def test_thinking_budget_applies_only_to_the_configured_stage() -> None:
    ok = '{"ok": true, "value": 7}'
    client, models, _ = gemini(response(ok), response(ok), thinking_budget={"decision": 4096})
    client.generate_structured("hello", Answer, stage="decision")
    client.generate_structured("hello", Answer, stage="market_view")
    decision, market_view = (call["config"] for call in models.calls)
    assert decision.thinking_config.thinking_budget == 4096
    assert market_view.thinking_config is None  # not listed: answers without thinking


def test_output_not_matching_the_schema_raises() -> None:
    client, _, _ = gemini(response('{"ok": "maybe"}'))
    with pytest.raises(LLMResponseError):
        client.generate_structured("hello", Answer)


def test_empty_output_raises() -> None:
    client, _, _ = gemini(response(None))
    with pytest.raises(LLMResponseError, match="no text"):
        client.generate_structured("hello", Answer)


def test_transient_errors_are_retried_with_backoff() -> None:
    ok = response('{"ok": true, "value": 1}')
    client, models, sleeps = gemini(server_error(503), server_error(429), ok)
    assert client.generate_structured("hello", Answer).output.value == 1
    assert len(models.calls) == 3
    assert sleeps == [5.0, 10.0]


def test_retries_are_bounded() -> None:
    client, models, _ = gemini(server_error(503), server_error(503), server_error(503))
    with pytest.raises(LLMError):
        client.generate_structured("hello", Answer)
    assert len(models.calls) == 3


def test_client_errors_are_not_retried() -> None:
    client, models, _ = gemini(server_error(400))
    with pytest.raises(LLMError):
        client.generate_structured("hello", Answer)
    assert len(models.calls) == 1


# --- Configuration -----------------------------------------------------------------------------


def test_missing_model_is_a_config_error() -> None:
    with pytest.raises(LLMConfigError, match="list-models"):
        make_client(LLMSettings(model=None))


def test_vertex_without_project_is_a_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    with pytest.raises(LLMConfigError, match="GCP project"):
        make_client(LLMSettings(model="m", gemini=GeminiSettings(backend="vertex")))


def test_api_key_backend_without_key_is_a_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with pytest.raises(LLMConfigError, match="GOOGLE_API_KEY"):
        make_client(LLMSettings(model="m", gemini=GeminiSettings(backend="api_key")))


def test_repo_settings_load() -> None:
    settings = load_settings()
    assert settings.llm.provider == "gemini"


# --- Fake client and prompts -------------------------------------------------------------------


def test_fake_client_returns_queued_answers_and_records_prompts() -> None:
    fake = FakeLLMClient([Answer(ok=True, value=1), '{"ok": false, "value": 2}'])
    assert fake.generate_structured("a", Answer).output.value == 1
    assert fake.generate_structured("b", Answer).output.value == 2
    assert fake.prompts == ["a", "b"]
    with pytest.raises(LLMError, match="no answers left"):
        fake.generate_structured("c", Answer)


def test_render_prompt_substitutes_and_rejects_missing_values() -> None:
    assert "<<<abc>>>" in render_prompt("ping", echo="abc")
    with pytest.raises(PromptError):
        render_prompt("ping")
    with pytest.raises(PromptError):
        render_prompt("no_such_prompt")


# --- Live ----------------------------------------------------------------------------------------


@pytest.mark.skipif(os.environ.get("DPLAN_LIVE_LLM") != "1", reason="set DPLAN_LIVE_LLM=1")
def test_live_structured_call() -> None:
    client = make_client(load_settings().llm)
    result = client.generate_structured(
        "Return ok=true and value=42 as JSON matching the schema.", Answer
    )
    assert result.output == Answer(ok=True, value=42)
    assert result.input_tokens > 0


def test_missing_credentials_become_a_config_error() -> None:
    from google.auth.exceptions import DefaultCredentialsError

    client, _, _ = gemini(DefaultCredentialsError("no ADC"))
    with pytest.raises(LLMConfigError, match="application-default login"):
        client.generate_structured("hello", Answer)


def test_fake_client_raises_like_a_real_provider_on_schema_mismatch() -> None:
    fake = FakeLLMClient(['{"ok": "maybe"}'])
    with pytest.raises(LLMResponseError):
        fake.generate_structured("a", Answer)
