"""How to build the day's PortfolioContext in code (market data + DataPack).

python scripts/demo_context.py
"""

from datetime import date

from dplan.context import ContextError, build_context, initial_state
from dplan.datapack import check_datapack, load_datapack
from dplan.market_data import get_daily_quotes, previous_trading_day
from dplan.models import load_universe
from dplan.orders import target_shares
from dplan.paths import REPO_ROOT

# 1. The plan for trade date T is priced at the close of the previous trading day.
trade_date = date(2026, 10, 15)
prev_day = previous_trading_day(trade_date)  # 2026-10-14 (skips weekends and holidays)
print("T =", trade_date, " T-1 =", prev_day)

# 2. Get T-1 quotes for the 150 stocks.
#    The first call downloads them and saves data/market/2026-10-14.json; later calls read it.
quotes = get_daily_quotes(prev_day, load_universe())
tsmc = quotes.quotes["2330"]
print("2330 close:", tsmc.close, " fill price (day's average):", round(tsmc.avg_price, 2))

# 3. Dry run before the competition: all cash, no holdings.
context = build_context(trade_date, initial_state(), quotes)
print("all cash -> prev_nav:", context.prev_nav, " holdings:", context.holdings)

# 4. A competition day: holdings, cash and NAV come from the DataPack downloaded from the backend.
#    (This one is the spec's example for 2026-10-28; its quotes must be of 2026-10-27.)
pack = load_datapack(REPO_ROOT / "tests" / "fixtures" / "datapack_TEAM_042_2026-10-28.json")
check_datapack(pack, date(2026, 10, 28), team_id="TEAM_042")  # wrong day/team/unsettled: error
print("DataPack:", pack.account.nav_tradable, "NAV,", pack.account.holdings_count, "holdings")
# Then: context_from_datapack(pack, <quotes of 2026-10-27>). The pipeline does steps 2 and 4 in
# one call: prepare_context(day, datapack=path, team_id=..., universe=...).

# 5. The context is what the next stages read, e.g. the official order formula.
shares = target_shares(0.20, context.prev_nav, context.prev_close["2330"])
print("2330 at 20% ->", shares, "shares")

# 6. Anything inconsistent raises instead of guessing (e.g. 10/26 is a holiday).
try:
    build_context(date(2026, 10, 26), initial_state(), quotes)
except ContextError as e:
    print("error:", e)
