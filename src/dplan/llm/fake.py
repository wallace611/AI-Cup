"""A scripted LLMClient for tests and offline runs. Never used in production."""

from collections.abc import Iterable

from pydantic import BaseModel, ValidationError

from dplan.llm.base import LLMError, LLMResponseError, LLMResult, T


class FakeLLMClient:
    """Returns queued answers in order and records every prompt it receives.

    Each queued answer is a model instance or a JSON string. Both are validated against the
    requested schema, as a real provider's output is (a ticker outside an enum fails here too).
    """

    provider = "other"
    model = "fake"

    def __init__(self, answers: Iterable[BaseModel | str]) -> None:
        self._answers = list(answers)
        self.prompts: list[str] = []
        self.stages: list[str | None] = []

    def generate_structured(
        self, prompt: str, schema: type[T], *, stage: str | None = None
    ) -> LLMResult[T]:
        self.prompts.append(prompt)
        self.stages.append(stage)
        if not self._answers:
            raise LLMError("FakeLLMClient has no answers left")  # a test setup error
        answer = self._answers.pop(0)
        try:  # same contract as the real providers
            if isinstance(answer, str):
                output = schema.model_validate_json(answer)
            else:
                output = schema.model_validate(answer.model_dump())
        except ValidationError as e:
            raise LLMResponseError(f"fake output does not match {schema.__name__}: {e}") from e
        return LLMResult[schema](
            output=output,
            provider=self.provider,
            model_version=self.model,
            input_tokens=len(prompt),
            output_tokens=len(output.model_dump_json()),
        )
