"""Independent re-derivation of order shares with the official formula.

Deliberately separate from the OrderGenerationModule (CLAUDE.md §6.8): if orders.py has a bug,
this check must not share it.

    target_shares = floor(target_weight * prev_nav / prev_close / 1000) * 1000
    order_shares  = target_shares - current_shares      (positive = BUY, negative = SELL)
"""

import math

from dplan.core.report import Finding, Severity
from dplan.core.rules import PortfolioEvaluation
from dplan.core.simulate import signed_shares


def official_target_shares(target_weight: float, prev_nav: int, prev_close: float) -> int:
    return math.floor(target_weight * prev_nav / prev_close / 1000) * 1000


def check_order_formula(ev: PortfolioEvaluation) -> list[Finding]:
    """Each decision's net order equals the formula result (C2: mismatch is a warning)."""
    actual: dict[str, int] = {}
    for order in ev.proposal.orders:
        actual[order.decision_ref] = actual.get(order.decision_ref, 0) + signed_shares(order)

    findings = []
    for i, d in enumerate(ev.proposal.decisions):
        price = ev.context.prev_close[d.ticker]
        held = ev.context.holdings.get(d.ticker, 0)
        target = official_target_shares(d.target_weight, ev.context.prev_nav, price)
        expected = target - held
        got = actual.get(d.decision_id, 0)
        if got == expected:
            continue
        msg = (
            f"{d.decision_id} {d.ticker}: orders total {got:+,} shares but the formula gives "
            f"{expected:+,} (floor({d.target_weight} x {ev.context.prev_nav:,} / {price} / 1000)"
            f" x 1000 = {target:,}; held {held:,})"
        )
        findings.append(Finding(rule_id="ORDER_FORMULA", severity=Severity.WARN, message=msg,
                                location=f"$.decisions[{i}]"))  # fmt: skip
    return findings
