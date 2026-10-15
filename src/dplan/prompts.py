"""Prompt templates live in prompts/ as files, never as inline strings (CLAUDE.md §7).

Templates use `$name` placeholders (string.Template), so JSON braces in a prompt need no
escaping. A missing placeholder value is an error, never silently left in the text.
"""

from string import Template

from dplan.paths import PROMPTS_DIR


class PromptError(Exception):
    """A template is missing or a placeholder has no value."""


def load_prompt(name: str) -> str:
    path = PROMPTS_DIR / f"{name}.md"
    if not path.is_file():
        raise PromptError(f"prompt template not found: {path}")
    return path.read_text(encoding="utf-8")


def render_prompt(name: str, **values: object) -> str:
    try:
        return Template(load_prompt(name)).substitute({k: str(v) for k, v in values.items()})
    except KeyError as e:
        raise PromptError(f"prompt {name!r} needs a value for {e}") from e
