"""The LLMClient interface every provider implements (CLAUDE.md §7)."""

from typing import Any, Generic, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """The provider call failed (network, quota, server) after retries."""


class LLMConfigError(LLMError):
    """The client cannot be built: missing model id, project, credentials..."""


class LLMResponseError(LLMError):
    """The provider answered, but not with JSON matching the requested schema."""


class LLMResult(BaseModel, Generic[T]):
    """A validated structured answer plus what agent_metadata needs."""

    model_config = ConfigDict(frozen=True)

    output: T
    provider: str  # agent_metadata.model_provider value, e.g. "google"
    model_version: str
    input_tokens: int
    output_tokens: int  # includes thinking tokens, which are billed as output


class LLMCall(BaseModel):
    """Usage of one LLM call, kept for agent_metadata after the result itself is consumed."""

    model_config = ConfigDict(frozen=True)

    provider: str
    model_version: str
    input_tokens: int
    output_tokens: int

    @classmethod
    def of(cls, result: "LLMResult[Any]") -> "LLMCall":
        return cls(
            provider=result.provider,
            model_version=result.model_version,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
        )


class LLMClient(Protocol):
    provider: str
    model: str

    def generate_structured(
        self, prompt: str, schema: type[T], *, stage: str | None = None
    ) -> LLMResult[T]:
        """Ask for a JSON answer matching `schema` (temperature 0) and validate it.

        `stage` names the pipeline stage (market_view, inferences, decision) so the provider
        can apply per-stage settings such as the thinking budget.
        """
        ...
