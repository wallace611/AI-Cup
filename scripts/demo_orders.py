"""How to turn decisions into orders with the official formula.

python scripts/demo_orders.py
"""

from dplan.models import Decision, load_portfolio_context
from dplan.orders import generate_orders, target_shares
from dplan.paths import REPO_ROOT

# 1. The portfolio after T-1: NAV 102,000,000; holds 2330 x 17,000 at 1480, ...
context = load_portfolio_context(REPO_ROOT / "tests" / "fixtures" / "context_2026-10-27.json")

# 2. The formula alone: floor(weight x NAV / close / 1000) x 1000.
print("2330 at 23% ->", target_shares(0.23, context.prev_nav, context.prev_close["2330"]), "shares")

# 3. Decisions -> orders (the difference between target and current shares).
decisions = [
    Decision(
        decision_id="D1", ticker="2330", action="TRIM", target_weight=0.23, inference_refs=["I1"]
    ),
    Decision(
        decision_id="D2", ticker="2454", action="BUY", target_weight=0.05, inference_refs=["I2"]
    ),
]
orders = generate_orders(decisions, context)

# 4. Each order carries its arithmetic in derivation_detail.
for order in orders:
    print(order.decision_ref, order.side, order.ticker, order.shares)
    print("   ", order.derivation_detail)
