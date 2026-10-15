"""OrderGenerationModule [code]: turn decisions into orders with the official formula only.

    target_shares = floor(target_weight * prev_nav / prev_close / 1000) * 1000
    order_shares  = target_shares - current_shares      (positive = BUY, negative = SELL)

Shares are never adjusted by hand and never computed by the LLM. The Validator re-derives
them independently (validator/formula.py).
"""

import math
from collections.abc import Iterable

from dplan.core.simulate import require_prices
from dplan.models import Decision, Order, PortfolioContext

LOT = 1000


class OrderGenerationError(Exception):
    """A decision cannot be expressed as a valid order (e.g. an odd-lot holding)."""


def target_shares(target_weight: float, prev_nav: int, prev_close: float) -> int:
    return math.floor(target_weight * prev_nav / prev_close / LOT) * LOT


def _fmt_price(price: float) -> str:
    return f"{price:.2f}".rstrip("0").rstrip(".")


def generate_orders(decisions: Iterable[Decision], context: PortfolioContext) -> list[Order]:
    """One order per decision whose formula result differs from the current holding.

    Raises MissingPriceError if a decided ticker has no T-1 close, and OrderGenerationError if
    the difference is not a whole number of lots (only possible with an odd-lot holding).
    """
    decisions = list(decisions)
    require_prices(context, {d.ticker for d in decisions})
    orders = []
    for d in decisions:
        price = context.prev_close[d.ticker]
        target = target_shares(d.target_weight, context.prev_nav, price)
        current = context.holdings.get(d.ticker, 0)
        delta = target - current
        if delta == 0:
            continue
        if delta % LOT:
            raise OrderGenerationError(
                f"{d.decision_id} {d.ticker}: holding {current:,} is not a whole number of lots, "
                f"so the order {delta:+,} cannot be placed in {LOT}-share lots"
            )
        side = "BUY" if delta > 0 else "SELL"
        detail = (
            f"target_shares = floor({d.target_weight}×{context.prev_nav:,} / {_fmt_price(price)}"
            f" / 1000)×1000 = {target:,}；現持 {current:,} → {side} {abs(delta):,}"
        )
        orders.append(
            Order(
                ticker=d.ticker,
                side=side,
                shares=abs(delta),
                decision_ref=d.decision_id,
                derivation_detail=detail,
            )
        )
    return orders
