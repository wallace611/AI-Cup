"""How to get the active ETFs' holdings and compute Active Share against a portfolio.

    python scripts/demo_etf_holdings.py

From the command line (the pipeline's context stage also does this):
    python -m dplan.etf_holdings
"""

from dplan.core.active_share import conservative_active_share
from dplan.pipeline import load_benchmarks

# 1. Load the newest saved holdings of every active ETF (data/active_etfs/<code>_<date>.json).
#    To download fresh ones: download_holdings(etf_codes()) from dplan.etf_holdings.
benchmarks = load_benchmarks()
etf = next(b for b in benchmarks if b.code == "00981A")
print(etf.code, "as of", etf.as_of, "| top 3:", list(etf.weights.items())[:3])

# 2. Active Share of a portfolio (weights as fractions of NAV) against each ETF.
ours = {"2330": 0.20, "2383": 0.08, "3017": 0.08, "3653": 0.08, "2454": 0.08, "3037": 0.08}
for b in benchmarks[:5]:
    print(b.code, f"{conservative_active_share(ours, b.weights):.1%}")

# 3. The one that matters is the lowest: below 15% on two days in a row can disqualify us.
lowest = min(benchmarks, key=lambda b: conservative_active_share(ours, b.weights))
print("closest ETF:", lowest.code, f"{conservative_active_share(ours, lowest.weights):.1%}")
