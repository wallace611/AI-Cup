"""A scripted LLMClient for tests and offline runs. Never used in production."""

from collections.abc import Iterable

from pydantic import BaseModel, ValidationError

from dplan.llm.base import LLMResponseError, LLMResult, T


class FakeLLMClient:
    """Returns queued answers in order and records every prompt it receives.

    Each queued answer is a model instance (returned as is, if it matches the requested
    schema) or a JSON string (validated against the requested schema, like a real provider).
    """

    provider = "other"
    model = "fake"

    def __init__(self, answers: Iterable[BaseModel | str]) -> None:
        self._answers = list(answers)
        self.prompts: list[str] = []

    def generate_structured(self, prompt: str, schema: type[T]) -> LLMResult[T]:
        self.prompts.append(prompt)
        if not self._answers:
            raise LLMResponseError("FakeLLMClient has no answers left")
        answer = self._answers.pop(0)
        if isinstance(answer, str):
            try:
                output = schema.model_validate_json(answer)
            except ValidationError as e:  # same contract as the real providers
                raise LLMResponseError(f"fake output does not match {schema.__name__}: {e}") from e
        elif isinstance(answer, schema):
            output = answer
        else:
            raise LLMResponseError(f"queued {type(answer).__name__}, asked for {schema.__name__}")
        return LLMResult[schema](
            output=output,
            provider=self.provider,
            model_version=self.model,
            input_tokens=len(prompt),
            output_tokens=len(output.model_dump_json()),
        )
