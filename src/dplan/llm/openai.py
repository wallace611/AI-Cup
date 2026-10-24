"""OpenAI (GPT) provider via the openai SDK's Chat Completions API, with strict JSON output.

Runs on Azure OpenAI when llm.openai.endpoint is set (llm.model is then the deployment name),
else on the OpenAI API.
"""

import os
import time
from collections.abc import Callable
from typing import Any

import openai
from openai.lib._pydantic import to_strict_json_schema
from pydantic import ValidationError

from dplan.llm.base import LLMConfigError, LLMError, LLMResponseError, LLMResult, T
from dplan.settings import LLMSettings, OpenAISettings

# Room for the answer itself, on top of any thinking budget (same reason as dplan.llm.gemini:
# a runaway answer is cut off early, fails to parse, and the stage re-asks).
MAX_ANSWER_TOKENS = 16_384

# Quota (429) and server-side errors are worth retrying; anything else is a real failure.
RETRYABLE_CODES = {429, 500, 502, 503, 504}

AZURE_KEY = "AZURE_OPENAI_API_KEY"
OPENAI_KEY = "OPENAI_API_KEY"


class OpenAIClient:
    provider = "openai"

    def __init__(
        self,
        model: str,
        client: Any,
        *,
        max_attempts: int = 3,
        backoff_seconds: float = 5.0,
        sleep: Callable[[float], None] = time.sleep,
        thinking_budget: dict[str, int] | None = None,
        reasoning_effort: str | None = None,
        temperature: float | None = 0.0,
        key_hint: str = "",
    ) -> None:
        self.model = model
        self._client = client
        self._thinking_budget = thinking_budget or {}
        self._reasoning_effort = reasoning_effort
        self._temperature = temperature
        self._key_hint = key_hint
        self._max_attempts = max_attempts
        self._backoff_seconds = backoff_seconds
        self._sleep = sleep

    @classmethod
    def from_settings(cls, settings: LLMSettings) -> "OpenAIClient":
        if not settings.model:
            raise LLMConfigError(
                "llm.model is not set in config/settings.yaml (on Azure: the deployment name)"
            )
        return cls(
            settings.model,
            make_openai_client(settings.openai),
            thinking_budget=settings.thinking_budget,
            reasoning_effort=settings.openai.reasoning_effort,
            temperature=settings.temperature,
            key_hint=key_hint(settings.openai),
        )

    def generate_structured(
        self, prompt: str, schema: type[T], *, stage: str | None = None
    ) -> LLMResult[T]:
        budget = self._thinking_budget.get(stage) if stage else None
        try:
            json_schema = to_strict_json_schema(schema)
        except Exception as e:  # the SDK refuses schemas strict mode cannot express
            raise LLMConfigError(
                f"{schema.__name__} cannot be sent as a strict OpenAI schema: {e}"
            ) from e
        request: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": schema.__name__, "schema": json_schema, "strict": True},
            },
            # Reasoning tokens count against this limit, so the stage's budget is added.
            "max_completion_tokens": MAX_ANSWER_TOKENS + (budget or 0),
            "seed": 0,
        }
        if self._reasoning_effort:
            request["reasoning_effort"] = self._reasoning_effort
        if self._temperature is not None:  # reasoning models reject it: set llm.temperature null
            request["temperature"] = self._temperature
        response = self._call(request)

        if not response.choices:
            raise LLMResponseError(f"{self.model} returned no choices")
        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise LLMResponseError(f"{self.model} answer was cut off (finish_reason=length)")
        message = choice.message
        if not message.content:
            note = f"refusal: {message.refusal}" if message.refusal else choice.finish_reason
            raise LLMResponseError(f"{self.model} returned no text ({note})")
        try:
            output = schema.model_validate_json(message.content)
        except ValidationError as e:
            raise LLMResponseError(
                f"{self.model} output does not match {schema.__name__}: {e}"
            ) from e

        usage = response.usage
        return LLMResult[schema](
            output=output,
            provider=self.provider,
            model_version=response.model or self.model,
            input_tokens=usage.prompt_tokens if usage else 0,
            output_tokens=usage.completion_tokens if usage else 0,  # includes reasoning tokens
        )

    def _call(self, request: dict[str, Any]) -> Any:
        for attempt in range(1, self._max_attempts + 1):
            try:
                return self._client.chat.completions.create(**request)
            except (openai.AuthenticationError, openai.PermissionDeniedError) as e:
                raise LLMConfigError(
                    f"OpenAI credentials are not usable: {e}{self._key_hint}"
                ) from e
            except openai.APIStatusError as e:
                if e.status_code not in RETRYABLE_CODES or attempt == self._max_attempts:
                    raise LLMError(f"{self.model} call failed: {e}") from e
            except openai.APIConnectionError as e:  # includes timeouts
                if attempt == self._max_attempts:
                    raise LLMError(f"{self.model} call failed: {e}") from e
            self._sleep(self._backoff_seconds * attempt)
        raise AssertionError("unreachable")


def key_hint(cfg: OpenAISettings) -> str:
    return f" (set the {AZURE_KEY if cfg.endpoint else OPENAI_KEY} environment variable)"


def make_openai_client(cfg: OpenAISettings) -> openai.OpenAI:
    """Build the SDK client (Azure when an endpoint is set). Retries are ours, not the SDK's."""
    name = AZURE_KEY if cfg.endpoint else OPENAI_KEY
    api_key = os.environ.get(name)
    if not api_key:
        raise LLMConfigError(f"the openai provider needs an API key{key_hint(cfg)}")
    if cfg.endpoint:
        return openai.AzureOpenAI(
            azure_endpoint=cfg.endpoint,
            api_version=cfg.api_version,
            api_key=api_key,
            max_retries=0,
        )
    return openai.OpenAI(api_key=api_key, max_retries=0)


def list_openai_models(cfg: OpenAISettings) -> list[str]:
    """GPT and o-series model ids the key can call (on Azure: models, not deployments)."""
    client = make_openai_client(cfg)
    try:
        ids = [m.id for m in client.models.list()]
    except (openai.AuthenticationError, openai.PermissionDeniedError) as e:
        raise LLMConfigError(f"OpenAI credentials are not usable: {e}{key_hint(cfg)}") from e
    except openai.APIError as e:
        raise LLMError(f"listing models failed: {e}") from e
    return sorted(i for i in ids if i.startswith(("gpt-", "o")))
