"""How to build the last-resort no-trade D-Plan (no LLM involved).

    python scripts/demo_fallback.py

The same from the command line:
    python -m dplan.fallback --date 2026-10-28 --context ctx.json --sources sources.json
"""

from datetime import date

from dplan.fallback import FallbackError, build_fallback_plan
from dplan.models import PortfolioContext, load_universe

# 1. A portfolio after T-1 that already satisfies the rules (22 holdings, cash 4.9%).
others = sorted(load_universe().tickers - {"2330"})[:21]
context = PortfolioContext(
    trade_date=date(2026, 10, 28),
    prev_nav=1_000_000_000,
    cash=49_200_000,
    holdings={"2330": 160_000, **{t: 340_000 for t in others}},
    prev_close={"2330": 1480.0, **{t: 100.0 for t in others}},
)

# 2. At least one source with the T-1 closes (from the SourceModule's sources.json).
sources = [
    {"source_id": "S1", "authority": "twse", "url": "https://www.twse.com.tw/",
     "content_as_of": "2026-10-27T14:30:00+08:00"},
]  # fmt: skip

# 3. Build it: every holding goes to no_trade_decisions, no orders.
plan = build_fallback_plan(context, sources, team_id="TEAM_DEMO", code_version="git:demo")
print("decisions:", len(plan.decisions), "| orders:", len(plan.orders))
print("no_trade:", len(plan.no_trade_decisions), "holdings")

# 4. When doing nothing would itself break a rule (day 1, all cash), it refuses.
day_one = PortfolioContext(trade_date=date(2026, 10, 27), prev_nav=10**9, cash=10**9)
try:
    build_fallback_plan(day_one, sources, team_id="TEAM_DEMO", code_version="git:demo")
except FallbackError as e:
    print("refused:", e)
