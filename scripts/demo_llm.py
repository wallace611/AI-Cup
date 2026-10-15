"""How to use the LLM interface: define a schema, render a prompt, call, read the result.

By default this runs offline with FakeLLMClient (scripted answers, no account needed).
With --live it calls the model configured in config/settings.yaml instead.

    conda activate ai-cup
    python scripts/demo_llm.py           # offline
    python scripts/demo_llm.py --live    # real model (after `python -m dplan.llm --ping` works)
"""

import argparse
import sys

from pydantic import BaseModel, Field

from dplan.llm import LLMClient, LLMConfigError, LLMError, LLMResponseError, make_client
from dplan.llm.fake import FakeLLMClient
from dplan.prompts import render_prompt
from dplan.settings import load_settings

sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]


# --- 1. Describe the answer you want as Pydantic models ----------------------------------------
# The model receives this as a JSON schema, and its answer is validated against it.
# Field descriptions are part of the schema, so they double as instructions.


class Number(BaseModel):
    name: str = Field(description="snake_case name, e.g. sox_chg_pct")
    value: float


class Fact(BaseModel):
    statement: str = Field(description="one short factual sentence")
    numbers: list[Number]


class Extraction(BaseModel):
    facts: list[Fact]


REPORT = (
    "Overnight, the Philadelphia Semiconductor Index (SOX) fell 1.8% and the Nasdaq 100 lost "
    "0.9%. TSMC's ADR dropped 1.5%. Taiwan index futures in the night session closed at 23,290."
)

# Scripted answers for offline mode: one good answer, then one that breaks the schema.
GOOD_ANSWER = Extraction(
    facts=[
        Fact(
            statement="費城半導體指數（SOX）下跌 1.8%，那斯達克 100 下跌 0.9%",
            numbers=[
                Number(name="sox_chg_pct", value=-1.8),
                Number(name="ndx_chg_pct", value=-0.9),
            ],
        ),
        Fact(
            statement="台積電 ADR 下跌 1.5%",
            numbers=[Number(name="tsm_adr_chg_pct", value=-1.5)],
        ),
        Fact(
            statement="台指期夜盤收 23,290 點",
            numbers=[Number(name="txf_night_close", value=23290)],
        ),
    ]
)
BAD_ANSWER = '{"facts": [{"statement": "SOX fell", "numbers": "-1.8"}]}'  # numbers is not a list


def build_client(live: bool) -> LLMClient:
    if not live:
        return FakeLLMClient([GOOD_ANSWER, BAD_ANSWER])
    # --- 2. Get the configured client (provider and model come from settings.yaml) -----------
    return make_client(load_settings().llm)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="call the configured real model")
    live = parser.parse_args().live

    try:
        client = build_client(live)
    except LLMConfigError as e:
        print(f"cannot build the client: {e}")
        return 1
    print(f"client: provider={client.provider} model={client.model}\n")

    # --- 3. Render the prompt from prompts/demo_extract.md ($report is filled in) -------------
    prompt = render_prompt("demo_extract", report=REPORT)
    print("--- prompt (first lines) ---")
    print("\n".join(prompt.splitlines()[:4]) + "\n...\n")

    # --- 4. Call: you get a validated Extraction object, never raw text -----------------------
    try:
        result = client.generate_structured(prompt, Extraction)
    except LLMResponseError as e:
        print(f"the model answered, but not in the requested shape: {e}")
        return 1
    except LLMError as e:
        print(f"the call failed (network, quota, credentials...): {e}")
        return 1

    print("--- result.output (an Extraction object) ---")
    for i, fact in enumerate(result.output.facts, start=1):
        values = ", ".join(f"{n.name}={n.value:g}" for n in fact.numbers)
        print(f"O{i}: {fact.statement}  [{values}]")

    # --- 5. Metadata for agent_metadata in the D-Plan ------------------------------------------
    print("\n--- result metadata ---")
    print(f"provider={result.provider} model_version={result.model_version}")
    print(f"input_tokens={result.input_tokens} output_tokens={result.output_tokens}")

    # --- 6. Code checks what the LLM cannot be trusted with ------------------------------------
    # Example: every extracted number must literally appear in the report (CLAUDE.md §6.2).
    print("\n--- check: do the numbers appear in the report? ---")
    for fact in result.output.facts:
        for n in fact.numbers:
            text = f"{abs(n.value):,g}" if n.value >= 1000 else f"{abs(n.value):g}"
            print(f"{n.name:16} {n.value:>10g}  {'found' if text in REPORT else 'NOT FOUND'}")

    # --- 7. What a schema violation looks like (offline mode only) -----------------------------
    if not live:
        print("\n--- a second call whose answer breaks the schema ---")
        try:
            client.generate_structured(prompt, Extraction)
        except LLMResponseError as e:
            print(f"LLMResponseError: {str(e).splitlines()[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
