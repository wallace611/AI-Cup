"""How to run the TRIM module in code: BUY -> HOLD -> TRIM on the same day and DataPack.

python scripts/demo_quant_trim.py
"""

from datetime import date

import pandas as pd

from dplan.datapack import DataPack
from dplan.quant.buy import compute_buy
from dplan.quant.config import load_buy_config, load_hold_config, load_trim_config
from dplan.quant.data import load_tej
from dplan.quant.hold import compute_hold
from dplan.quant.pool import load_pool
from dplan.quant.trim import compute_trim

pd.set_option("display.width", 200)
pd.set_option("display.max_columns", None)
data, pool = load_tej(), load_pool()
as_of, trade = date(2026, 10, 1), date(2026, 10, 2)

# 1. A DataPack holding 3 stocks; 3037 (87,000 x 1,215) is 10.6% of NAV, over its 10% cap.
close = data.panel("close_raw", until=as_of).iloc[-1]
shares = {"2330": 40_000, "2454": 20_000, "3037": 87_000}
pack = DataPack.model_validate({
    "schema_version": "3.0", "doc_type": "DataPack", "team_id": "TEAM_DEMO",
    "trade_date": trade.isoformat(), "as_of_date": as_of.isoformat(),
    "generated_at": "2026-10-01T19:00:00+08:00", "missing": [],
    "prev_day_orders": {"outcome": "executed", "void_reasons": [], "excluded_codes": []},
    "account": {"cash": 5e7, "cash_ratio_tradable": 0.05, "nav_tradable": 1e9, "aum": 1e9,
                "receivable_cash": 0, "holdings_count": 3},
    "holdings": [{"code": c, "shares": s, "receivable_shares": 0, "close_price": float(close[c]),
                  "tradable_weight": s * float(close[c]) / 1e9} for c, s in shares.items()],
    "compliance": {"violations": 0, "notices": 0, "incidents": []},
})  # fmt: skip

# 2. BUY and HOLD of the same day come first: TRIM reads HOLD's statuses and factors.
buy = compute_buy(data, pool, load_buy_config(), as_of=as_of, trade_date=trade)
hold = compute_hold(
    data,
    pool,
    buy.signals,
    load_hold_config(),
    pack,
    None,
    as_of=as_of,
    trade_date=trade,
    team_id="TEAM_DEMO",
)

# 3. Trim proposals. previous=None on the first day; afterwards yesterday's TRIM state.
trim = compute_trim(
    hold,
    pack,
    load_trim_config(),
    None,
    as_of=as_of,
    trade_date=trade,
    team_id="TEAM_DEMO",
    dates=data.dates,
)
columns = ["status", "proposed_target_shares", "proposed_sell_shares", "target_weight", "reason"]
print(trim.signals[columns])

# 4. The whole batch (fees, cash, holding count, caps) is checked before anything is ready.
print(trim.quality["basket"]["problems"])
