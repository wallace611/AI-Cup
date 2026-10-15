"""Rules on the decisions and orders themselves; no portfolio state needed.

Shared by the Validator (document stage) and the ConstraintChecker. Each rule takes a
TradeProposal and returns findings.
"""

from collections import Counter
from collections.abc import Callable

from dplan.core.proposal import TradeProposal
from dplan.core.report import Finding, Severity

DecisionRule = Callable[[TradeProposal], list[Finding]]

SIDE_FOR_ACTION = {"BUY": "BUY", "ADD": "BUY", "TRIM": "SELL", "SELL_ALL": "SELL"}


def _reject(rule_id: str, message: str, location: str | None = None) -> Finding:
    return Finding(rule_id=rule_id, severity=Severity.REJECT, message=message, location=location)


def check_order_decision(p: TradeProposal) -> list[Finding]:
    """Each order matches its decision's ticker and direction; at most one order per decision."""
    decisions = {d.decision_id: d for d in p.decisions}
    findings = []
    for i, order in enumerate(p.orders):
        loc = f"$.orders[{i}]"
        decision = decisions.get(order.decision_ref)
        if decision is None:
            continue  # reported by REF_ORPHAN
        if order.ticker != decision.ticker:
            msg = (
                f"order ticker {order.ticker} differs from {decision.decision_id} "
                f"ticker {decision.ticker}"
            )
            findings.append(_reject("ORDER_DECISION", msg, loc))
        expected_side = SIDE_FOR_ACTION[decision.action]
        if order.side != expected_side:
            msg = (
                f"order side {order.side} contradicts {decision.decision_id} action "
                f"{decision.action} (expected {expected_side})"
            )
            findings.append(_reject("ORDER_DECISION", msg, loc))
    for ref, count in Counter(o.decision_ref for o in p.orders).items():
        if count > 1:
            msg = f"{ref} has {count} orders; at most one allowed"
            findings.append(_reject("ORDER_DECISION", msg, "$.orders"))
    return findings


def check_ticker_dup(p: TradeProposal) -> list[Finding]:
    """A ticker appears at most once across decisions and no_trade_decisions together."""
    places: dict[str, list[str]] = {}
    for d in p.decisions:
        places.setdefault(d.ticker, []).append(d.decision_id)
    for n in p.no_trade_decisions:
        places.setdefault(n.ticker, []).append("no_trade")
    return [
        _reject("TICKER_DUP", f"{ticker} appears more than once: {where}")
        for ticker, where in places.items()
        if len(where) > 1
    ]


def check_action_weight(p: TradeProposal) -> list[Finding]:
    """SELL_ALL targets weight 0; every other action targets a positive weight."""
    findings = []
    for i, d in enumerate(p.decisions):
        loc = f"$.decisions[{i}].target_weight"
        if d.action == "SELL_ALL" and d.target_weight != 0:
            msg = f"{d.decision_id} SELL_ALL must have target_weight 0, got {d.target_weight}"
            findings.append(_reject("ACTION_WEIGHT", msg, loc))
        elif d.action != "SELL_ALL" and d.target_weight == 0:
            msg = f"{d.decision_id} {d.action} with target_weight 0 should be SELL_ALL"
            findings.append(_reject("ACTION_WEIGHT", msg, loc))
    return findings


def check_funding_target(p: TradeProposal) -> list[Finding]:
    """funding_for is only on sells, and only points to BUY/ADD decisions."""
    decisions = {d.decision_id: d for d in p.decisions}
    findings = []
    for i, d in enumerate(p.decisions):
        if not d.funding_for:
            continue
        loc = f"$.decisions[{i}].funding_for"
        if d.action not in ("TRIM", "SELL_ALL"):
            msg = f"{d.decision_id} is {d.action}; funding_for is only allowed on TRIM/SELL_ALL"
            findings.append(_reject("FUNDING_TARGET", msg, loc))
        for ref in d.funding_for:
            target = decisions.get(ref)
            if target is not None and target.action not in ("BUY", "ADD"):
                msg = f"{d.decision_id} funds {ref}, which is {target.action}, not BUY/ADD"
                findings.append(_reject("FUNDING_TARGET", msg, loc))
    return findings


def check_cash_range_order(p: TradeProposal) -> list[Finding]:
    low, high = p.posture.target_cash_pct_range
    if low <= high:
        return []
    msg = f"target_cash_pct_range lower bound {low} exceeds upper bound {high}"
    return [_reject("CASH_RANGE_ORDER", msg, "$.market_view.posture.target_cash_pct_range")]


DECISION_RULES: dict[str, DecisionRule] = {
    "ORDER_DECISION": check_order_decision,
    "TICKER_DUP": check_ticker_dup,
    "ACTION_WEIGHT": check_action_weight,
    "FUNDING_TARGET": check_funding_target,
    "CASH_RANGE_ORDER": check_cash_range_order,
}
