"""How to build the day's PortfolioContext in code (market_data + context).

python scripts/demo_context.py
"""

from datetime import date

from dplan.context import ContextError, PortfolioState, build_context, initial_state
from dplan.market_data import get_daily_quotes, previous_trading_day
from dplan.models import load_universe
from dplan.orders import target_shares

# 1. The plan for trade date T is priced at the close of the previous trading day.
trade_date = date(2026, 10, 15)
prev_day = previous_trading_day(trade_date)  # 2026-10-14 (skips weekends and holidays)
print("T =", trade_date, " T-1 =", prev_day)

# 2. Get T-1 quotes for the 150 stocks.
#    The first call downloads them and saves data/market/2026-10-14.json; later calls read it.
quotes = get_daily_quotes(prev_day, load_universe())
tsmc = quotes.quotes["2330"]
print("2330 close:", tsmc.close, " fill price (day's average):", round(tsmc.avg_price, 2))

# 3. Day 1: all cash, no holdings.
context = build_context(trade_date, initial_state(), quotes)
print("day 1 -> prev_nav:", context.prev_nav, " holdings:", context.holdings)

# 4. Later days: our holdings and cash after the T-1 close (will come from the ledger).
state = PortfolioState(as_of=prev_day, cash=752_200_000, holdings={"2330": 80_000, "2317": 200_000})
context = build_context(trade_date, state, quotes)
print("later day -> prev_nav:", context.prev_nav)  # cash + sum(shares x close)

# 5. The context is what the next stages read, e.g. the official order formula.
shares = target_shares(0.20, context.prev_nav, context.prev_close["2330"])
print("2330 at 20% ->", shares, "shares")

# 6. Anything inconsistent raises instead of guessing (e.g. 10/26 is a holiday).
try:
    build_context(date(2026, 10, 26), initial_state(), quotes)
except ContextError as e:
    print("error:", e)
