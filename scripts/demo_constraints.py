"""How the ConstraintChecker is called after the DecisionModule, and what a retry gets.

python scripts/demo_constraints.py
"""

from datetime import date

from dplan.constraints import check_constraints
from dplan.models import Decision, NoTradeDecision, PortfolioContext, Posture, load_universe

# 1. A compliant portfolio after T-1: 2330 at 23.7% plus 21 stocks at 3.4%, cash 4.9%.
universe = load_universe()
others = sorted(universe.tickers - {"2330"})
held, new = others[:21], others[21]
context = PortfolioContext(
    trade_date=date(2026, 10, 27),
    prev_nav=1_000_000_000,
    cash=49_200_000,
    holdings={"2330": 160_000, **{t: 340_000 for t in held}},
    prev_close={"2330": 1480.0, new: 100.0, **{t: 100.0 for t in held}},
)

# 2. What the LLM stages decided: trim 2330 to fund a new 2% position, keep the rest.
posture = Posture(net_exposure_intent="hold", target_cash_pct_range=(0.03, 0.08))
decisions = [
    Decision(
        decision_id="D1",
        ticker="2330",
        action="TRIM",
        target_weight=0.22,
        inference_refs=["I1"],
        funding_for=["D2"],
    ),
    Decision(decision_id="D2", ticker=new, action="BUY", target_weight=0.02, inference_refs=["I2"]),
]
no_trade = [NoTradeDecision(ticker=t, reason_refs=["I3"]) for t in held]

# 3. Check: generates the orders, simulates with fees, runs every rule with internal limits.
result = check_constraints(
    posture,
    decisions,
    no_trade,
    context=context,
    universe=universe,
    inference_ids={"I1", "I2", "I3"},
    benchmarks=[],  # no active ETF holdings yet
)
print("passed:", result.passed)
print("orders:", [(o.side, o.ticker, o.shares) for o in result.proposal.orders])

# 4. If the LLM had bought 12% instead, this feedback goes into the retry prompt.
greedy = [decisions[0], decisions[1].model_copy(update={"target_weight": 0.12})]
retry = check_constraints(
    posture,
    greedy,
    no_trade,
    context=context,
    universe=universe,
    inference_ids={"I1", "I2", "I3"},
    benchmarks=[],
)
print("passed:", retry.passed)
print(retry.feedback())
