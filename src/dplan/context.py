"""Build the PortfolioContext for a trade date: our holdings after T-1 plus T-1 closes [code].

Where the holdings come from is decided elsewhere (day 1: all cash; later: the ledger, or a
copy of the competition backend's holdings). This module only joins them with market data:

    python -m dplan.context --date 2026-10-27 --initial
    python -m dplan.context --date 2026-10-28 --state data/ledger/2026-10-27.json
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from dplan.market_data import (
    DailyQuotes,
    MarketDataError,
    get_daily_quotes,
    is_trading_day,
    previous_trading_day,
)
from dplan.models import PortfolioContext, load_universe
from dplan.models.dplan import Ticker
from dplan.paths import RUNS_DIR

INITIAL_CASH = 1_000_000_000
CONTEXT_FILENAME = "portfolio_context.json"


class ContextError(Exception):
    """The holdings and the market data cannot be joined into a valid context."""


class PortfolioState(BaseModel):
    """Our settled holdings and cash after the close of `as_of` (fees and tax deducted).

    `as_of` is None before the first trading day (all cash).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    as_of: date | None
    cash: int
    holdings: dict[Ticker, int] = Field(default_factory=dict)


def initial_state() -> PortfolioState:
    return PortfolioState(as_of=None, cash=INITIAL_CASH, holdings={})


def load_state(path: Path) -> PortfolioState:
    return PortfolioState.model_validate_json(path.read_text(encoding="utf-8"))


def build_context(trade_date: date, state: PortfolioState, quotes: DailyQuotes) -> PortfolioContext:
    """Value `state` at the T-1 closes in `quotes`. `prev_close` covers every stock that traded."""
    if not is_trading_day(trade_date):
        raise ContextError(f"{trade_date} is not a trading day")
    expected = previous_trading_day(trade_date)
    if quotes.date != expected:
        raise ContextError(f"plan for {trade_date} needs closes of {expected}, got {quotes.date}")
    if state.as_of is not None and state.as_of != expected:
        raise ContextError(f"holdings are as of {state.as_of}, the plan needs {expected}")

    closes = quotes.closes()
    unpriced = sorted(set(state.holdings) - set(closes))
    if unpriced:
        raise ContextError(
            f"no close on {quotes.date} for held {unpriced} (no trades that day); "
            "check how the organizer values such a stock before going on"
        )
    nav = state.cash + sum(shares * closes[t] for t, shares in state.holdings.items())
    return PortfolioContext(
        trade_date=trade_date,
        prev_nav=round(nav),
        cash=state.cash,
        holdings=dict(state.holdings),
        prev_close=closes,
    )


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m dplan.context")
    parser.add_argument("--date", required=True, type=date.fromisoformat, help="trade date T")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--initial", action="store_true", help="day 1: all cash, no holdings")
    source.add_argument("--state", type=Path, help="PortfolioState JSON (holdings after T-1)")
    parser.add_argument("--refresh", action="store_true", help="download quotes even if cached")
    args = parser.parse_args()

    if not is_trading_day(args.date):
        print(f"error: {args.date} is not a trading day")
        return 2
    state = initial_state() if args.initial else load_state(args.state)
    try:
        quotes = get_daily_quotes(
            previous_trading_day(args.date), load_universe(), refresh=args.refresh
        )
        context = build_context(args.date, state, quotes)
    except (MarketDataError, ContextError) as e:
        print(f"error: {e}")
        return 2

    out = RUNS_DIR / args.date.isoformat() / CONTEXT_FILENAME
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(context.model_dump(mode="json"), indent=2), encoding="utf-8")
    print(f"closes of {quotes.date} ({len(quotes.quotes)} traded, no trades: {quotes.no_trade})")
    print(
        f"prev_nav {context.prev_nav:,} | cash {context.cash:,} "
        f"({context.cash / context.prev_nav:.2%}) | holdings {len(context.holdings)}"
    )
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
