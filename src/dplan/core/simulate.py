"""Estimate the portfolio after a plan's orders, at T-1 closing prices.

This mirrors how the organizer checks a plan on receipt: every order is valued at the T-1
close and the result is compared with the T-1 NAV. Actual fills happen at the T-day VWAP,
so the real settled numbers will drift slightly from this estimate.
"""

from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict

from dplan.models import Order, PortfolioContext

BUY_FEE_RATE = 0.001425
SELL_FEE_RATE = 0.001425
SELL_TAX_RATE = 0.003


class MissingPriceError(Exception):
    """The context has no T-1 close for a ticker that must be valued."""

    def __init__(self, tickers: Iterable[str]) -> None:
        self.tickers = sorted(tickers)
        super().__init__(f"no prev_close in the portfolio context for {self.tickers}")


def require_prices(context: PortfolioContext, tickers: Iterable[str]) -> None:
    missing = set(tickers) - context.prev_close.keys()
    if missing:
        raise MissingPriceError(missing)


def signed_shares(order: Order) -> int:
    """Positive for BUY, negative for SELL."""
    return order.shares if order.side == "BUY" else -order.shares


class Simulation(BaseModel):
    """Portfolio after all orders fill at the T-1 close. Amounts in NTD."""

    model_config = ConfigDict(frozen=True)

    nav: int
    holdings_after: dict[str, int]  # non-zero positions only; negative means oversold
    weights_after: dict[str, float]
    buy_amount: int
    sell_amount: int
    fees: int
    cash_after: int

    @property
    def net_buy(self) -> int:
        """Buy amount minus sell amount (positive = net buying)."""
        return self.buy_amount - self.sell_amount

    @property
    def cash_pct(self) -> float:
        return self.cash_after / self.nav

    @property
    def holding_count(self) -> int:
        return sum(1 for shares in self.holdings_after.values() if shares > 0)


def simulate(
    context: PortfolioContext, orders: Iterable[Order], *, include_fees: bool = False
) -> Simulation:
    """Apply `orders` to `context`.

    With include_fees=False this matches the organizer's on-receipt estimate. Set it to True
    for a conservative cash estimate (fee and tax rounding mode is not confirmed yet).
    """
    orders = list(orders)
    require_prices(context, set(context.holdings) | {o.ticker for o in orders})

    holdings = dict(context.holdings)
    buy_amount = sell_amount = 0
    fees = 0.0
    for order in orders:
        amount = round(order.shares * context.prev_close[order.ticker])
        if order.side == "BUY":
            buy_amount += amount
            fees += amount * BUY_FEE_RATE
        else:
            sell_amount += amount
            fees += amount * (SELL_FEE_RATE + SELL_TAX_RATE)
        holdings[order.ticker] = holdings.get(order.ticker, 0) + signed_shares(order)

    holdings = {t: s for t, s in holdings.items() if s != 0}
    fee_total = round(fees) if include_fees else 0
    return Simulation(
        nav=context.prev_nav,
        holdings_after=holdings,
        weights_after={
            t: s * context.prev_close[t] / context.prev_nav for t, s in holdings.items()
        },
        buy_amount=buy_amount,
        sell_amount=sell_amount,
        fees=fee_total,
        cash_after=context.cash - buy_amount + sell_amount - fee_total,
    )
