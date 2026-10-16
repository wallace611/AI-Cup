"""Ask for a structured answer, check it in code, and ask again with the problems listed.

Used by every [LLM] stage: the model's answer must pass deterministic checks (references exist,
coverage, limits). A rejected answer is sent back once with the problems; if the next answer
still fails, AnswerRejectedError stops the stage. All calls count for agent_metadata.
"""

from collections.abc import Callable

from dplan.llm.base import LLMCall, LLMClient, LLMError, T
from dplan.prompts import render_prompt


class AnswerRejectedError(LLMError):
    """The model's answers kept failing our checks."""

    def __init__(self, stage: str, problems: list[str], calls: list[LLMCall]) -> None:
        self.problems = problems
        self.calls = calls
        listed = "\n".join(f"- {p}" for p in problems)
        super().__init__(f"{stage}: answer rejected after {len(calls)} attempt(s):\n{listed}")


def ask_checked(
    client: LLMClient,
    prompt: str,
    schema: type[T],
    check: Callable[[T], list[str]],
    *,
    stage: str,
    attempts: int = 2,
) -> tuple[T, list[LLMCall]]:
    """The first answer for which `check` returns no problems, plus every call made."""
    calls: list[LLMCall] = []
    current = prompt
    problems: list[str] = []
    for _ in range(attempts):
        result = client.generate_structured(current, schema)
        calls.append(LLMCall.of(result))
        problems = check(result.output)
        if not problems:
            return result.output, calls
        current = prompt + render_prompt(
            "fix_errors",
            errors="\n".join(f"- {p}" for p in problems),
            previous=result.output.model_dump_json(indent=2),
        )
    raise AnswerRejectedError(stage, problems, calls)
