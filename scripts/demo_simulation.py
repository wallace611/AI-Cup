"""How to simulate the portfolio after orders (core.simulate).

python scripts/demo_simulation.py
"""

from dplan.core.simulate import simulate
from dplan.models import Order, load_portfolio_context
from dplan.paths import REPO_ROOT

# 1. The portfolio after T-1 and the orders to apply.
context = load_portfolio_context(REPO_ROOT / "tests" / "fixtures" / "context_2026-10-28.json")
orders = [
    Order(ticker="2330", side="SELL", shares=2000, decision_ref="D1"),
    Order(ticker="2454", side="BUY", shares=4000, decision_ref="D2"),
]

# 2. Simulate: every order fills at the T-1 close (no fees, like the organizer's check).
sim = simulate(context, orders)
print("buy", sim.buy_amount, "| sell", sim.sell_amount, "| net", sim.net_buy)
print("cash after:", sim.cash_after, f"({sim.cash_pct:.2%})")
print("holdings after:", sim.holdings_after)
print("2330 weight after:", f"{sim.weights_after['2330']:.2%}")

# 3. With fees and tax, for a conservative cash estimate.
with_fees = simulate(context, orders, include_fees=True)
print("fees + tax:", with_fees.fees, "| cash after:", f"{with_fees.cash_pct:.2%}")
