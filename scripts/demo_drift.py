"""How overweight through price drift is counted and enforced.

python scripts/demo_drift.py
"""

import tempfile
from datetime import date
from pathlib import Path

from dplan.constraints import check_constraints
from dplan.drift import drift_days
from dplan.models import NoTradeDecision, PortfolioContext, Posture, load_universe

universe = load_universe()
held = sorted(universe.tickers - {"2330"})[:25]
big = held[0]

# 1. Every pipeline run saves runs/<date>/portfolio_context.json. Here: three days in a row in
#    which `big` closed at 11% of NAV (over the 10% cap) only because its price rose.
context = PortfolioContext(
    trade_date=date(2026, 10, 30),
    prev_nav=1_000_000_000,
    cash=50_000_000,
    holdings={big: 1_100_000, **{t: 350_000 for t in held[1:]}},
    prev_close={t: 100.0 for t in held},
)
runs = Path(tempfile.mkdtemp())
for day in (date(2026, 10, 28), date(2026, 10, 29), date(2026, 10, 30)):
    (runs / day.isoformat()).mkdir()
    saved = context.model_copy(update={"trade_date": day})
    (runs / day.isoformat() / "portfolio_context.json").write_text(saved.model_dump_json())

# 2. Count the days over the cap, as the pipeline does before the DecisionModule.
days = drift_days(date(2026, 10, 30), runs_dir=runs)
print("days over the cap:", days)

# 3. On day 3 a plan that leaves it untouched is sent back to the model.
result = check_constraints(
    Posture(net_exposure_intent="hold", target_cash_pct_range=(0.03, 0.10)),
    [],
    [NoTradeDecision(ticker=t, reason_refs=["I1"]) for t in held],
    context=context,
    universe=universe,
    inference_ids={"I1"},
    benchmarks=None,
    drift_days=days,
)
print(result.feedback())
