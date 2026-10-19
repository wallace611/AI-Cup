"""How to run the SWAP module in code: BUY -> HOLD -> TRIM -> SELL -> SWAP on one day and DataPack.

python scripts/demo_quant_swap.py
"""

from datetime import date

import pandas as pd

from dplan.datapack import DataPack
from dplan.quant.buy import compute_buy
from dplan.quant.config import (
    load_buy_config,
    load_hold_config,
    load_sell_config,
    load_swap_config,
    load_trim_config,
)
from dplan.quant.data import load_tej
from dplan.quant.hold import compute_hold
from dplan.quant.pool import load_pool
from dplan.quant.sell import compute_sell
from dplan.quant.swap import compute_swap
from dplan.quant.trim import compute_trim

pd.set_option("display.width", 200)
pd.set_option("display.max_columns", None)
data, pool = load_tej(), load_pool()
as_of, trade = date(2026, 10, 1), date(2026, 10, 2)
day = {"as_of": as_of, "trade_date": trade, "team_id": "TEAM_DEMO"}

# 1. A DataPack holding the first 20 stocks of the pool, about 4.5% of NAV each, cash 10%.
close = data.panel("close_raw", until=as_of).iloc[-1]
shares = {c: int(45e6 / close[c] // 1000 * 1000) for c in pool.codes[:20]}
pack = DataPack.model_validate({
    "schema_version": "3.0", "doc_type": "DataPack", "team_id": "TEAM_DEMO",
    "trade_date": trade.isoformat(), "as_of_date": as_of.isoformat(),
    "generated_at": "2026-10-01T19:00:00+08:00", "missing": [],
    "prev_day_orders": {"outcome": "executed", "void_reasons": [], "excluded_codes": []},
    "account": {"cash": 1e8, "cash_ratio_tradable": 0.10, "nav_tradable": 1e9, "aum": 1e9,
                "receivable_cash": 0, "holdings_count": 20},
    "holdings": [{"code": c, "shares": s, "receivable_shares": 0, "close_price": float(close[c]),
                  "tradable_weight": s * float(close[c]) / 1e9} for c, s in shares.items()],
    "compliance": {"violations": 0, "notices": 0, "incidents": []},
})  # fmt: skip

# 2. The four modules before SWAP, all on the same day and DataPack (previous=None: first day).
trim_cfg = load_trim_config()
buy = compute_buy(data, pool, load_buy_config(), as_of=as_of, trade_date=trade)
hold = compute_hold(data, pool, buy.signals, load_hold_config(), pack, None, **day)
trim = compute_trim(hold, pack, trim_cfg, None, dates=data.dates, **day)
sell = compute_sell(hold, trim, pack, load_sell_config(), trim_cfg, None, dates=data.dates, **day)

# 3. SWAP: the day's single plan (sells from SELL, replacement and cash allocation buys).
swap = compute_swap(buy, hold, sell, pack, pool, load_swap_config(), None, dates=data.dates, **day)
print(swap.plan[["action", "origin", "shares", "target_shares", "target_weight"]])

# 4. What is still unresolved, and the net exposure that will become the posture intent.
print(swap.quality["problems"])
print(swap.quality["intent"], round(swap.quality["net_exposure"], 4))

# 5. Save the state; tomorrow's run reads it back as `previous`.
#    save_state(swap.state, Path("runs/2026-10-02/quant/next_swap_state.json"))
