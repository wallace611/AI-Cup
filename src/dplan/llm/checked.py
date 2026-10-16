"""Ask for a structured answer, check it in code, and ask again with the problems listed.

Used by every [LLM] stage: the model's answer must pass deterministic checks (references exist,
coverage, limits). A rejected answer is sent back with the problems; if the answers keep
failing, AnswerRejectedError stops the stage. An answer that cannot be read at all (broken
JSON, typically a number written as an endless run of digits and cut off) counts as rejected
too: at temperature 0 the same prompt would give the same output, so the re-ask adds a note.
All readable calls count for agent_metadata (an unreadable one reports no usage), and every
rejected answer is kept with its problems as evidence of how the agent corrected itself.
"""

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from dplan.llm.base import LLMCall, LLMClient, LLMError, LLMResponseError, T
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
        attempts = len(rejected)  # unreadable answers have no call record, so count rejections
        super().__init__(f"{stage}: answer rejected after {attempts} attempt(s):\n{listed}")


UNREADABLE = (
    "your answer could not be read ({error}). Answer again with valid JSON in the requested "
    "format: write every number with at most 4 decimal places (0.045), never a long run of digits"
)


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
        try:
            result = client.generate_structured(current, schema, stage=stage)
        except LLMResponseError as e:
            error = " ".join(str(e).splitlines()[:2])[:300]
            problems = [UNREADABLE.format(error=error)]
            rejected.append(Rejection(stage=stage, answer={"unreadable": error}, problems=problems))
            current = prompt + render_prompt(
                "fix_errors",
                errors=f"- {problems[0]}",
                previous="(not shown: it could not be read)",
            )
            continue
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
