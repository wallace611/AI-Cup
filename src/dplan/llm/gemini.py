"""Gemini provider via the google-genai SDK, on Vertex AI or the Gemini Developer API."""

import os
import time
from collections.abc import Callable
from typing import Any

from google import genai
from google.auth.exceptions import GoogleAuthError
from google.genai import errors, types
from pydantic import ValidationError

from dplan.llm.base import LLMConfigError, LLMError, LLMResponseError, LLMResult, T
from dplan.settings import LLMSettings

# Room for the answer itself, on top of any thinking budget. A runaway answer (a number written
# as an endless run of digits) is cut off here instead of running on for tens of thousands of
# tokens; the cut-off answer fails to parse and the stage re-asks (dplan.llm.checked).
MAX_ANSWER_TOKENS = 16_384

# Quota (429) and server-side errors are worth retrying; anything else is a real failure.
RETRYABLE_CODES = {429, 500, 502, 503, 504}

AUTH_HINT = " (for the vertex backend run: gcloud auth application-default login)"


class GeminiClient:
    provider = "google"

    def __init__(
        self,
        model: str,
        client: Any,
        *,
        max_attempts: int = 3,
        backoff_seconds: float = 5.0,
        sleep: Callable[[float], None] = time.sleep,
        thinking_budget: dict[str, int] | None = None,
        temperature: float | None = 0.0,
    ) -> None:
        self.model = model
        self._client = client
        self._thinking_budget = thinking_budget or {}
        self._temperature = temperature
        self._max_attempts = max_attempts
        self._backoff_seconds = backoff_seconds
        self._sleep = sleep

    @classmethod
    def from_settings(cls, settings: LLMSettings) -> "GeminiClient":
        if not settings.model:
            raise LLMConfigError(
                "llm.model is not set in config/settings.yaml; "
                "run `python -m dplan.llm --list-models` to see the options"
            )
        return cls(
            settings.model,
            make_genai_client(settings),
            thinking_budget=settings.thinking_budget,
            temperature=settings.temperature,
        )

    def generate_structured(
        self, prompt: str, schema: type[T], *, stage: str | None = None
    ) -> LLMResult[T]:
        budget = self._thinking_budget.get(stage) if stage else None
        config = types.GenerateContentConfig(
            temperature=self._temperature,  # None: the model's default
            seed=0,
            response_mime_type="application/json",
            response_json_schema=schema.model_json_schema(),
            thinking_config=types.ThinkingConfig(thinking_budget=budget) if budget else None,
            max_output_tokens=MAX_ANSWER_TOKENS + (budget or 0),
        )
        response = self._call(prompt, config)

        text = response.text
        if not text:
            reason = response.candidates[0].finish_reason if response.candidates else None
            raise LLMResponseError(f"{self.model} returned no text (finish_reason={reason})")
        try:
            output = schema.model_validate_json(text)
        except ValidationError as e:
            raise LLMResponseError(
                f"{self.model} output does not match {schema.__name__}: {e}"
            ) from e

        usage = response.usage_metadata
        return LLMResult[schema](
            output=output,
            provider=self.provider,
            model_version=response.model_version or self.model,
            input_tokens=(usage.prompt_token_count or 0) if usage else 0,
            output_tokens=(
                (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)
                if usage
                else 0
            ),
        )

    def _call(self, prompt: str, config: types.GenerateContentConfig) -> Any:
        for attempt in range(1, self._max_attempts + 1):
            try:
                return self._client.models.generate_content(
                    model=self.model, contents=prompt, config=config
                )
            except GoogleAuthError as e:
                raise LLMConfigError(
                    f"Google Cloud credentials are not usable: {e}{AUTH_HINT}"
                ) from e
            except errors.APIError as e:
                if e.code not in RETRYABLE_CODES or attempt == self._max_attempts:
                    raise LLMError(f"{self.model} call failed: {e}") from e
                self._sleep(self._backoff_seconds * attempt)
        raise AssertionError("unreachable")


def make_genai_client(settings: LLMSettings) -> genai.Client:
    """Build the SDK client for the configured backend; fail clearly on missing config."""
    gemini = settings.gemini
    if gemini.backend == "vertex":
        project = gemini.project or os.environ.get("GOOGLE_CLOUD_PROJECT")
        if not project:
            raise LLMConfigError(
                "vertex backend needs a GCP project: set llm.gemini.project in "
                "config/settings.yaml or the GOOGLE_CLOUD_PROJECT environment variable"
            )
        try:
            return genai.Client(vertexai=True, project=project, location=gemini.location)
        except GoogleAuthError as e:
            raise LLMConfigError(f"Google Cloud credentials are not usable: {e}{AUTH_HINT}") from e
    api_key = os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        raise LLMConfigError("api_key backend needs the GOOGLE_API_KEY environment variable")
    return genai.Client(api_key=api_key)


def list_gemini_models(settings: LLMSettings) -> list[str]:
    """Model ids the configured account can call."""
    client = make_genai_client(settings)
    try:
        names = [m.name or "" for m in client.models.list()]
    except GoogleAuthError as e:
        raise LLMConfigError(f"Google Cloud credentials are not usable: {e}{AUTH_HINT}") from e
    except errors.APIError as e:
        raise LLMError(f"listing models failed: {e}") from e
    return sorted(n.rsplit("/", 1)[-1] for n in names if "gemini" in n)
