"""LLM layer: Gemini and OpenAI clients against stub SDKs, the fake client, settings, prompts.

The live test only runs with DPLAN_LIVE_LLM=1 and a configured config/settings.yaml.
"""

import os
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from google.genai import errors
from pydantic import BaseModel

from dplan.llm import LLMConfigError, LLMError, LLMResponseError, make_client
from dplan.llm.fake import FakeLLMClient
from dplan.llm.gemini import GeminiClient
from dplan.llm.openai import OpenAIClient
from dplan.prompts import PromptError, render_prompt
from dplan.settings import GeminiSettings, LLMSettings, OpenAISettings, load_settings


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
    client, models, _ = gemini(response(ok), response(ok), thinking_budget={"review": 4096})
    client.generate_structured("hello", Answer, stage="review")
    client.generate_structured("hello", Answer, stage="other")
    review, other = (call["config"] for call in models.calls)
    assert review.thinking_config.thinking_budget == 4096
    assert other.thinking_config is None  # not listed: answers without thinking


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
    assert settings.llm.provider in ("gemini", "openai")


# --- OpenAIClient ------------------------------------------------------------------------------


def chat(
    content: str | None, *, finish: str = "stop", refusal: str | None = None
) -> SimpleNamespace:
    message = SimpleNamespace(content=content, refusal=refusal)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish)],
        model="gpt-test-2026",
        usage=SimpleNamespace(prompt_tokens=90, completion_tokens=40),
    )


class StubCompletions:
    """Stands in for openai.OpenAI().chat.completions: returns or raises queued items."""

    def __init__(self, *items: Any) -> None:
        self.items = list(items)
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def gpt(*items: Any, **kwargs: Any) -> tuple[OpenAIClient, StubCompletions, list[float]]:
    completions = StubCompletions(*items)
    sleeps: list[float] = []
    sdk = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    client = OpenAIClient("gpt-test", sdk, sleep=sleeps.append, **kwargs)
    return client, completions, sleeps


def openai_error(code: int) -> openai.APIStatusError:
    request = httpx.Request("POST", "https://example.openai.azure.com/")
    cls = {401: openai.AuthenticationError, 429: openai.RateLimitError}.get(
        code, openai.InternalServerError if code >= 500 else openai.BadRequestError
    )
    return cls("x", response=httpx.Response(code, request=request), body=None)


def test_openai_call_parses_output_and_counts_tokens() -> None:
    client, _, _ = gpt(chat('{"ok": true, "value": 7}'))
    result = client.generate_structured("hello", Answer)
    assert result.output == Answer(ok=True, value=7)
    assert (result.input_tokens, result.output_tokens) == (90, 40)
    assert (result.provider, result.model_version) == ("openai", "gpt-test-2026")


def test_openai_request_uses_temperature_zero_and_a_strict_schema() -> None:
    client, completions, _ = gpt(chat('{"ok": true, "value": 7}'))
    client.generate_structured("hello", Answer)
    call = completions.calls[0]
    assert call["temperature"] == 0 and "reasoning_effort" not in call
    assert call["messages"] == [{"role": "user", "content": "hello"}]
    fmt = call["response_format"]["json_schema"]
    assert (fmt["name"], fmt["strict"]) == ("Answer", True)
    assert fmt["schema"]["additionalProperties"] is False


def test_temperature_comes_from_settings_for_both_providers() -> None:
    client, models, _ = gemini(response('{"ok": true, "value": 7}'), temperature=0.7)
    client.generate_structured("hello", Answer)
    assert models.calls[0]["config"].temperature == 0.7
    client, completions, _ = gpt(chat('{"ok": true, "value": 7}'), temperature=0.7)
    client.generate_structured("hello", Answer)
    assert completions.calls[0]["temperature"] == 0.7


def test_temperature_out_of_range_is_rejected() -> None:
    with pytest.raises(ValueError, match="temperature"):
        LLMSettings(temperature=3)


def test_openai_reasoning_model_sends_effort_and_no_temperature() -> None:
    client, completions, _ = gpt(
        chat('{"ok": true, "value": 7}'),
        reasoning_effort="low",
        temperature=None,
        thinking_budget={"review": 4096},
    )
    client.generate_structured("hello", Answer, stage="review")
    call = completions.calls[0]
    assert call["reasoning_effort"] == "low" and "temperature" not in call
    assert call["max_completion_tokens"] == 16_384 + 4096


def test_openai_cut_off_answer_is_a_response_error() -> None:
    client, _, _ = gpt(chat('{"ok": tr', finish="length"))
    with pytest.raises(LLMResponseError, match="cut off"):
        client.generate_structured("hello", Answer)


def test_openai_refusal_is_a_response_error() -> None:
    client, _, _ = gpt(chat(None, refusal="no"))
    with pytest.raises(LLMResponseError, match="refusal: no"):
        client.generate_structured("hello", Answer)


def test_openai_output_not_matching_the_schema_raises() -> None:
    client, _, _ = gpt(chat('{"ok": "maybe"}'))
    with pytest.raises(LLMResponseError, match="does not match Answer"):
        client.generate_structured("hello", Answer)


def test_openai_transient_errors_are_retried_with_backoff() -> None:
    client, completions, sleeps = gpt(
        openai_error(429), openai_error(503), chat('{"ok": true, "value": 1}')
    )
    assert client.generate_structured("hello", Answer).output.value == 1
    assert len(completions.calls) == 3 and sleeps == [5.0, 10.0]


def test_openai_retries_are_bounded_and_client_errors_are_not_retried() -> None:
    client, _, _ = gpt(openai_error(500), openai_error(500), openai_error(500))
    with pytest.raises(LLMError, match="call failed"):
        client.generate_structured("hello", Answer)
    client, completions, sleeps = gpt(openai_error(400))
    with pytest.raises(LLMError, match="call failed"):
        client.generate_structured("hello", Answer)
    assert len(completions.calls) == 1 and sleeps == []


def test_openai_bad_key_is_a_config_error() -> None:
    client, _, _ = gpt(openai_error(401), key_hint=" (set AZURE_OPENAI_API_KEY)")
    with pytest.raises(LLMConfigError, match="AZURE_OPENAI_API_KEY"):
        client.generate_structured("hello", Answer)


def test_azure_without_key_is_a_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    azure = OpenAISettings(endpoint="https://x.openai.azure.com/")
    with pytest.raises(LLMConfigError, match="AZURE_OPENAI_API_KEY"):
        make_client(LLMSettings(provider="openai", model="dep", openai=azure))


def test_azure_client_is_built_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "k")
    azure = OpenAISettings(endpoint="https://x.openai.azure.com/", api_version="2024-12-01-preview")
    client = make_client(LLMSettings(provider="openai", model="dep", openai=azure))
    assert isinstance(client, OpenAIClient) and client.model == "dep"
    assert isinstance(client._client, openai.AzureOpenAI)


def test_openai_api_without_endpoint_uses_openai_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(LLMConfigError, match="OPENAI_API_KEY"):
        make_client(LLMSettings(provider="openai", model="gpt-x"))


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
