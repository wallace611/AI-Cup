"""Connectivity check for the configured LLM.

    python -m dplan.llm --list-models    # model ids this account can call
    python -m dplan.llm --ping           # one structured call with the configured model

Exit code 0 on success, 1 on any failure (with the reason printed).
"""

import argparse
import sys
import time

from pydantic import BaseModel

from dplan.llm import LLMError, make_client
from dplan.prompts import render_prompt
from dplan.settings import load_settings


class Ping(BaseModel):
    ok: bool
    answer: str
    echo: str


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m dplan.llm")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list-models", action="store_true")
    group.add_argument("--ping", action="store_true")
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]

    settings = load_settings().llm
    if settings.provider == "gemini":
        print(f"provider=gemini backend={settings.gemini.backend} model={settings.model}")
    else:
        where = settings.openai.endpoint or "api.openai.com"
        print(f"provider=openai endpoint={where} model={settings.model}")
    try:
        if args.list_models:
            if settings.provider == "gemini":
                from dplan.llm.gemini import list_gemini_models

                names = list_gemini_models(settings)
            else:
                from dplan.llm.openai import list_openai_models

                names = list_openai_models(settings.openai)
            for name in names:
                print(f"  {name}")
            return 0

        client = make_client(settings)
        echo = "D-Plan ping 12345"
        started = time.monotonic()
        result = client.generate_structured(render_prompt("ping", echo=echo), Ping)
        elapsed = time.monotonic() - started
    except LLMError as e:
        print(f"FAILED: {e}")
        return 1

    out = result.output
    print(f"model_version={result.model_version} ({elapsed:.1f}s)")
    print(f"tokens: input {result.input_tokens}, output {result.output_tokens}")
    print(f"output: {out.model_dump_json()}")
    if out.ok and out.echo == echo:
        print("OK: structured output works")
        return 0
    print("FAILED: the answer does not follow the instructions")
    return 1


if __name__ == "__main__":
    sys.exit(main())
