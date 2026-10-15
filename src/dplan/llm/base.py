"""The LLMClient interface every provider implements (CLAUDE.md §7)."""

from typing import Generic, Protocol, TypeVar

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


class LLMClient(Protocol):
    provider: str
    model: str

    def generate_structured(self, prompt: str, schema: type[T]) -> LLMResult[T]:
        """Ask for a JSON answer matching `schema` (temperature 0) and validate it."""
        ...
