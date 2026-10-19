"""How to run the BUY module on the TEJ data in code.

python scripts/demo_quant_buy.py
"""

from datetime import date

from dplan.quant.buy import compute_buy
from dplan.quant.config import load_buy_config
from dplan.quant.data import load_tej
from dplan.quant.pool import load_pool

# 1. The newest TEJ export (data/tej/), the 106-stock pool with its 12 groups, the settings.
data = load_tej()
pool = load_pool()
cfg = load_buy_config()

# 2. Score the pool with data up to t for the plan of T.
#    SIGNAL_BUY: only stocks passing every buy condition; INITIAL_BUILD: every ready stock (day 1).
result = compute_buy(data, pool, cfg, as_of=date(2026, 10, 1), trade_date=date(2026, 10, 2))
print(result.quality["eligible"], "ready,", result.quality["candidates"], "candidates")

# 3. One row per stock: factors, scores, conditions and the buy preference.
top = result.signals.sort_values("S", ascending=False).head(5)
print(top[["name", "group_id", "S", "L", "candidate", "buy_preference"]].round(3))

# 4. The candidates and how the buy budget would be split among them.
print(result.candidates[["name", "buy_preference"]].round(3))
