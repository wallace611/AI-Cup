"""The whole quant chain on real data, from the all-cash first day through four more trading days:
BUY -> HOLD -> TRIM -> SELL -> SWAP, then the plan checked against the competition rules.

Each day reads the settled DataPack (here: built from yesterday's plan, assumed filled at the
close) and each module reads its own state from the day before. That state is what turns a
single weak day into a watch, two in a row into an exit, and keeps a sold stock out for 5 days.

python scripts/demo_quant_chain.py
"""

import pandas as pd

from dplan.datapack import DataPack
from dplan.models import load_universe
from dplan.pipeline import load_benchmarks
from dplan.quant.buy import compute_buy
from dplan.quant.compliance import check_plan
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
universe, benchmarks = load_universe(), load_benchmarks()
buy_cfg, hold_cfg, trim_cfg = load_buy_config(), load_hold_config(), load_trim_config()
sell_cfg, swap_cfg = load_sell_config(), load_swap_config()

# 0. Day 1 starts with NAV 1,000,000,000, all cash, and no module state.
dates = [d.date() for d in data.dates[-100:]]  # 09-22 ... 10-01: five decisions
shares: dict[str, int] = {}
cash = 1e9
hold_state = trim_state = sell_state = swap_state = None

for as_of, trade in zip(dates, dates[1:], strict=False):
    print(f"\n======== decide on {as_of} (settled) for trade date {trade} ========")

    # 1. The DataPack of this day: holdings, cash and NAV at the as_of close.
    close = data.panel("close_raw", until=as_of).iloc[-1]
    nav = cash + sum(s * close[c] for c, s in shares.items())
    pack = DataPack.model_validate({
        "schema_version": "3.0", "doc_type": "DataPack", "team_id": "TEAM_DEMO",
        "trade_date": trade.isoformat(), "as_of_date": as_of.isoformat(),
        "generated_at": f"{as_of}T19:00:00+08:00", "missing": [],
        "prev_day_orders": {"outcome": "executed", "void_reasons": [], "excluded_codes": []},
        "account": {"cash": cash, "cash_ratio_tradable": cash / nav, "nav_tradable": nav,
                    "aum": nav, "receivable_cash": 0, "holdings_count": len(shares)},
        "holdings": [{"code": c, "shares": s, "receivable_shares": 0,
                      "close_price": float(close[c]), "tradable_weight": s * close[c] / nav}
                     for c, s in shares.items()],
        "compliance": {"violations": 0, "notices": 0, "incidents": []},
    })  # fmt: skip
    print(f"book: {len(shares)} holdings, cash {cash / nav:.1%}, NAV {nav:,.0f}")
    day = {"as_of": as_of, "trade_date": trade, "team_id": "TEAM_DEMO"}

    # 2. BUY scores all 106 stocks: sector rotation, residual momentum, trend, flows, revenue.
    #    Daily, only stocks passing every entry rule are candidates. On the all-cash first day
    #    every stock with complete data is (INITIAL_BUILD), ranked by the same score.
    mode = "INITIAL_BUILD" if not shares else "SIGNAL_BUY"
    buy = compute_buy(data, pool, buy_cfg, as_of=as_of, trade_date=trade, mode=mode)
    print(f"BUY ({mode}): {len(buy.candidates)} candidates")

    # 3. HOLD judges each holding: healthy -> HOLD, a pullback -> HOLD_GRACE (3 days),
    #    still weak after that or hard risk -> REVIEW_RISK (handed to TRIM / SELL).
    hold = compute_hold(data, pool, buy.signals, hold_cfg, pack, hold_state, **day)
    if not hold.signals.empty:
        print("HOLD:", hold.signals["status"].value_counts().to_dict())

    # 4. TRIM cuts REVIEW_RISK holdings by 25/50/75% of the first day's shares (by severity),
    #    and cuts anything over its 10% cap back to 9.5%.
    trim = compute_trim(hold, pack, trim_cfg, trim_state, dates=data.dates, **day)

    # 5. SELL exits completely: hard risk at once, severe weakness or weakness after the top trim
    #    only on the 2nd day in a row. An exit intent stays until filled or 2 healthy days.
    sell = compute_sell(hold, trim, pack, sell_cfg, trim_cfg, sell_state, dates=data.dates, **day)

    # 6. SWAP turns it into one plan: SELL's sells and TRIM's cuts, the signal buys, a
    #    compliance fill when the signals cannot keep 20 holdings or cash under 22%, and at most
    #    one confirmed opportunity swap. Day 1 is the initial build instead (22 stocks, cash 15%).
    swap = compute_swap(buy, hold, sell, pack, pool, swap_cfg, swap_state, dates=data.dates, **day)
    print(swap.plan[["action", "origin", "shares", "target_shares", "target_weight"]])
    basket = swap.quality["basket"]
    print(f"after: {basket['holdings_after']} holdings, cash {basket['cash_ratio_after']:.1%}, "
          f"intent {swap.quality['intent']}, plan_ready {swap.quality['plan_ready']}")  # fmt: skip

    # 7. Confirm with the competition rules (the same code the D-Plan Validator uses):
    #    official order formula, oversell, universe, cash, holding count, caps, Active Share.
    report = check_plan(swap.plan, pack, trade_date=trade, intent=swap.quality["intent"],
                        universe=universe, benchmarks=benchmarks)  # fmt: skip
    print("rules:", report.summary())

    # 8. Tomorrow: every module reads today's state, and the plan is assumed filled at the close.
    hold_state, trim_state, sell_state, swap_state = hold.state, trim.state, sell.state, swap.state
    cash += basket["sell_amount"] - basket["buy_amount"] - basket["fee"] - basket["tax"]
    shares |= {c: int(q) for c, q in swap.plan["target_shares"].items()}
    shares = {c: s for c, s in shares.items() if s > 0}
