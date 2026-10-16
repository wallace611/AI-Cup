"""How to call an LLM through the LLMClient interface.

python scripts/demo_llm.py           # offline: FakeLLMClient returns a scripted answer
python scripts/demo_llm.py --live    # the model in config/settings.yaml
"""

import sys

from pydantic import BaseModel, Field

from dplan.llm import make_client
from dplan.llm.fake import FakeLLMClient
from dplan.prompts import render_prompt
from dplan.settings import load_settings


# 1. Describe the answer you want as Pydantic models (field descriptions guide the model).
class Fact(BaseModel):
    statement: str = Field(description="one short factual sentence")
    numbers: dict[str, float] = Field(description="snake_case name -> value")


class Extraction(BaseModel):
    facts: list[Fact]


# 2. Get a client. The real one comes from settings.yaml; the fake one needs no account.
if "--live" in sys.argv:
    client = make_client(load_settings().llm)
else:
    scripted = Extraction(facts=[Fact(statement="SOX 下跌 1.8%", numbers={"sox_chg_pct": -1.8})])
    client = FakeLLMClient([scripted])

# 3. Render the prompt template prompts/demo_extract.md ($report is filled in).
report = "Overnight, the Philadelphia Semiconductor Index (SOX) fell 1.8%."
prompt = render_prompt("demo_extract", report=report)

# 4. Call. You get a validated Extraction object, never raw text.
result = client.generate_structured(prompt, Extraction)
for fact in result.output.facts:
    print(fact.statement, fact.numbers)

# 5. Token counts and model version, for agent_metadata.
print(result.provider, result.model_version, result.input_tokens, result.output_tokens)
