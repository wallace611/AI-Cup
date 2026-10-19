"""Check a quant plan against the competition rules, with the shared rule code [code].

SWAP's own batch check works on its estimates. This is the confirmation: the plan's target
weights go through the official order formula (dplan.orders), and the resulting orders through
the same portfolio rules the ConstraintChecker and the Validator apply to a D-Plan
(dplan.core.rules): oversell, the 150-stock universe, cash, holding count, weight caps and
Active Share against every active ETF. A plan that passes here passes those rules in the D-Plan.

Rules that need the reasoning chain or decisions (coverage, posture, funding_for) are checked
when the D-Plan is built.
"""

from collections.abc import Sequence
from datetime import date

import pandas as pd

from dplan.core.active_share import EtfHoldings
from dplan.core.limits import INTERNAL_LIMITS, Limits
from dplan.core.proposal import TradeProposal
from dplan.core.report import Finding, Severity, ValidationReport
from dplan.core.rules import PORTFOLIO_RULES, PortfolioEvaluation
from dplan.datapack import DataPack
from dplan.models import Order, PortfolioContext, Posture, Universe
from dplan.orders import target_shares

RULES = ("OVERSELL", "UNIVERSE", "CASH_LIMIT", "HOLDING_COUNT", "WEIGHT_LIMIT", "ACTIVE_SHARE")


def plan_context(plan: pd.DataFrame, pack: DataPack, trade_date: date) -> PortfolioContext:
    """The settled book of the DataPack, priced at its closes (new stocks at the plan's price)."""
    holdings = {h.code: h.shares for h in pack.holdings or [] if h.shares > 0}
    prices = {h.code: h.close_price for h in pack.holdings or [] if h.shares > 0}
    if len(plan):
        prices |= {c: float(p) for c, p in plan["price"].items() if c not in prices}
    return PortfolioContext(
        trade_date=trade_date,
        prev_nav=round(pack.account.nav_tradable),
        cash=round(pack.account.cash),
        holdings=holdings,
        prev_close=prices,
    )


def plan_orders(plan: pd.DataFrame, context: PortfolioContext) -> tuple[list[Order], list[Finding]]:
    """Orders from the plan's target weights by the official formula, and every place where the
    formula does not give back the planned shares."""
    orders, findings = [], []
    for i, (code, r) in enumerate(plan.iterrows(), start=1):
        target = target_shares(
            float(r["target_weight"]), context.prev_nav, context.prev_close[code]
        )
        if target != r["target_shares"]:
            planned = int(r["target_shares"])
            msg = f"{code}: weight {r['target_weight']} gives {target:,} shares, not {planned:,}"
            findings.append(Finding(rule_id="ORDER_FORMULA", severity=Severity.REJECT, message=msg))
        delta = target - context.holdings.get(code, 0)
        if delta:
            side = "BUY" if delta > 0 else "SELL"
            orders.append(Order(ticker=code, side=side, shares=abs(delta), decision_ref=f"D{i}"))
    return orders, findings


def check_plan(
    plan: pd.DataFrame,
    pack: DataPack,
    *,
    trade_date: date,
    intent: str,
    universe: Universe,
    benchmarks: Sequence[EtfHoldings],
    limits: Limits = INTERNAL_LIMITS,
) -> ValidationReport:
    """The plan's orders under the shared portfolio rules, fees included (as the
    ConstraintChecker does). `benchmarks`: the active ETF holdings (dplan.pipeline.load_benchmarks);
    an empty list reports Active Share as unchecked."""
    context = plan_context(plan, pack, trade_date)
    orders, findings = plan_orders(plan, context)
    posture = Posture(
        net_exposure_intent=intent,
        target_cash_pct_range=(limits.min_cash_pct, limits.max_cash_pct),
    )
    proposal = TradeProposal(posture=posture, decisions=[], no_trade_decisions=[], orders=orders)
    ev = PortfolioEvaluation.build(
        proposal, context, universe, limits, include_fees=True, benchmarks=list(benchmarks)
    )
    for name in RULES:
        findings += PORTFOLIO_RULES[name](ev)
    return ValidationReport(findings=findings)
