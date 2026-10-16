"""Ask for a structured answer, check it in code, and ask again with the problems listed.

Used by every [LLM] stage: the model's answer must pass deterministic checks (references exist,
coverage, limits). A rejected answer is sent back with the problems; if the answers keep
failing, AnswerRejectedError stops the stage. All calls count for agent_metadata, and every
rejected answer is kept with its problems as evidence of how the agent corrected itself.
"""

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from dplan.llm.base import LLMCall, LLMClient, LLMError, T
from dplan.prompts import render_prompt


class Rejection(BaseModel):
    """One answer that failed our checks, and why."""

    stage: str
    answer: dict[str, Any]
    problems: list[str]


class AnswerRejectedError(LLMError):
    """The model's answers kept failing our checks."""

    def __init__(self, stage: str, rejected: list[Rejection], calls: list[LLMCall]) -> None:
        self.rejected = rejected
        self.problems = rejected[-1].problems
        self.calls = calls
        listed = "\n".join(f"- {p}" for p in self.problems)
        super().__init__(f"{stage}: answer rejected after {len(calls)} attempt(s):\n{listed}")


def ask_checked(
    client: LLMClient,
    prompt: str,
    schema: type[T],
    check: Callable[[T], list[str]],
    *,
    stage: str,
    attempts: int = 2,
) -> tuple[T, list[LLMCall], list[Rejection]]:
    """The first answer for which `check` returns no problems, every call, and the rejections."""
    calls: list[LLMCall] = []
    rejected: list[Rejection] = []
    current = prompt
    for _ in range(attempts):
        result = client.generate_structured(current, schema, stage=stage)
        calls.append(LLMCall.of(result))
        problems = check(result.output)
        if not problems:
            return result.output, calls, rejected
        rejected.append(
            Rejection(stage=stage, answer=result.output.model_dump(), problems=problems)
        )
        current = prompt + render_prompt(
            "fix_errors",
            errors="\n".join(f"- {p}" for p in problems),
            previous=result.output.model_dump_json(indent=2),
        )
    raise AnswerRejectedError(stage, rejected, calls)
