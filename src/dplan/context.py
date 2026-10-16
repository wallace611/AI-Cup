"""Build the PortfolioContext for a trade date: our holdings after T-1 plus T-1 closes [code].

In the competition the holdings, cash and NAV come from the organizer's DataPack (dplan.datapack).
Without one (dry runs before the competition) the portfolio is all cash:

    python -m dplan.context --date 2026-10-28 --datapack datapack.json
    python -m dplan.context --date 2026-10-15 --initial
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from dplan.datapack import (
    DataPackError,
    check_datapack,
    context_from_datapack,
    load_datapack,
    price_differences,
)
from dplan.market_data import (
    DailyQuotes,
    MarketDataError,
    get_daily_quotes,
    is_trading_day,
    previous_trading_day,
)
from dplan.models import PortfolioContext, Universe, load_universe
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


def prepare_context(
    day: date,
    *,
    datapack: Path | None,
    team_id: str,
    universe: Universe,
    refresh: bool = False,
    allow_unlisted: bool = False,
) -> tuple[PortfolioContext, list[str]]:
    """The context for `day` from a DataPack (None: all cash, for dry runs), plus notes for the
    human running the pipeline (voided orders, violations so far, price mismatches).

    `allow_unlisted` is for dry runs of past dates only (see dplan.market_data).
    Raises ContextError, DataPackError or MarketDataError.
    """
    if not is_trading_day(day):
        raise ContextError(f"{day} is not a trading day")
    quotes = get_daily_quotes(
        previous_trading_day(day), universe, refresh=refresh, allow_unlisted=allow_unlisted
    )
    if datapack is None:
        return build_context(day, initial_state(), quotes), ["no DataPack: all-cash dry run"]

    pack = load_datapack(datapack)
    check_datapack(pack, day, team_id)
    context = context_from_datapack(pack, quotes)
    notes = []
    orders = pack.prev_day_orders
    if orders.outcome == "voided":
        notes.append(f"the previous day's orders were VOIDED: {orders.void_reasons}")
    if orders.excluded_codes:
        notes.append(f"the previous day's orders for {orders.excluded_codes} did not fill")
    if pack.compliance.violations:
        notes.append(f"violation days so far: {pack.compliance.violations} (3 = disqualified)")
    for incident in pack.compliance.incidents:
        if incident.date == pack.as_of_date:
            notes.append(f"{incident.status} {incident.check_code}: {incident.message}")
    for code, (theirs, ours) in price_differences(pack, quotes).items():
        notes.append(f"{code} close: DataPack {theirs:g}, exchange {ours:g} (DataPack used)")
    return context, notes


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m dplan.context")
    parser.add_argument("--date", required=True, type=date.fromisoformat, help="trade date T")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--datapack", type=Path, help="the DataPack downloaded from the backend")
    source.add_argument("--initial", action="store_true", help="dry run: all cash, no holdings")
    parser.add_argument("--refresh", action="store_true", help="download quotes even if cached")
    args = parser.parse_args()

    from dplan.settings import load_settings

    try:
        context, notes = prepare_context(
            args.date,
            datapack=args.datapack,
            team_id=load_settings().team_id,
            universe=load_universe(),
            refresh=args.refresh,
        )
    except (MarketDataError, ContextError, DataPackError) as e:
        print(f"error: {e}")
        return 2
    for note in notes:
        print(f"note: {note}")

    out = RUNS_DIR / args.date.isoformat() / CONTEXT_FILENAME
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(context.model_dump(mode="json"), indent=2), encoding="utf-8")
    print(
        f"prev_nav {context.prev_nav:,} | cash {context.cash:,} "
        f"({context.cash / context.prev_nav:.2%}) | holdings {len(context.holdings)}"
    )
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
