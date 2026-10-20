"""How to run the quant engine in code: the quant and reasoning stages, then the whole pipeline.

Writes to runs/demo/ (never to the real runs/). Needs the TEJ export in data/tej/.

python scripts/demo_quant_pipeline.py
"""

from datetime import date

from dplan.context import prepare_context
from dplan.market_data import DailyQuotes, quotes_path
from dplan.models import load_universe
from dplan.paths import RUNS_DIR
from dplan.pipeline import load_benchmarks, run_pipeline
from dplan.quant.day import all_cash_pack, run_quant
from dplan.quant.reasoning import build_reasoning

runs = RUNS_DIR / "demo"
day = date(2026, 10, 1)  # trade date T, priced at the 09-30 closes
universe, benchmarks = load_universe(), load_benchmarks()

# 1. The context stage's output: holdings, cash and T-1 closes (here all cash, no DataPack).
context, _ = prepare_context(day, datapack=None, team_id="TEAM_DEMO", universe=universe)

# 2. The quant stage: five modules + the rule check; writes runs/demo/2026-10-01/quant/.
plan = run_quant(
    context, all_cash_pack(context, "TEAM_DEMO"), team_id="TEAM_DEMO", runs_dir=runs,
    universe=universe, benchmarks=benchmarks,
)  # fmt: skip
print(plan.mode, len(plan.rows), "trades | intent", plan.intent, "| ready", plan.ready)

# 3. The reasoning stage: the plan as D-Plan layers, checked by the ConstraintChecker.
quotes = DailyQuotes.model_validate_json(quotes_path(plan.as_of).read_text(encoding="utf-8"))
reasoning = build_reasoning(plan, context, quotes, universe, benchmarks=benchmarks)
print(reasoning.market_view.logic)
print(reasoning.inferences[0].logic)
print("ConstraintChecker passed:", reasoning.constraints.passed)

# 4. Or every stage at once (the CLI: --date 2026-10-01 --initial --engine quant).
report = run_pipeline(day, team_id="TEAM_DEMO", engine="quant", runs_dir=runs)
print("upload allowed:", report.clean)
