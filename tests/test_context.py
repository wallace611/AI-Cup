"""PortfolioContext = our holdings after T-1, valued at the T-1 closes."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from dplan.context import INITIAL_CASH, ContextError, PortfolioState, build_context, initial_state
from dplan.market_data import DailyQuotes, Quote

T = date(2026, 10, 28)
T_MINUS_1 = date(2026, 10, 27)


def quotes(day: date = T_MINUS_1, **closes: float) -> DailyQuotes:
    closes = closes or {"2330": 1480.0, "2317": 210.0, "2454": 1250.0}
    return DailyQuotes(
        date=day,
        fetched_at=datetime(2026, 10, 27, 19, 40, tzinfo=ZoneInfo("Asia/Taipei")),
        urls=[],
        quotes={t: Quote(close=c, volume=1000, value=round(c * 1000)) for t, c in closes.items()},
    )


def test_day_one_is_all_cash() -> None:
    context = build_context(date(2026, 10, 27), initial_state(), quotes(date(2026, 10, 23)))
    assert context.prev_nav == context.cash == INITIAL_CASH
    assert context.holdings == {}
    assert set(context.prev_close) == {"2330", "2317", "2454"}  # every traded stock is buyable


def test_nav_is_cash_plus_holdings_at_close() -> None:
    state = PortfolioState(as_of=T_MINUS_1, cash=6_475_000, holdings={"2330": 17_000})
    context = build_context(T, state, quotes())
    assert context.prev_nav == 6_475_000 + 17_000 * 1480


def test_closes_must_be_from_the_previous_trading_day() -> None:
    with pytest.raises(ContextError, match="needs closes of 2026-10-23"):
        build_context(date(2026, 10, 27), initial_state(), quotes(date(2026, 10, 22)))


def test_holdings_must_be_as_of_the_previous_trading_day() -> None:
    stale = PortfolioState(as_of=date(2026, 10, 23), cash=INITIAL_CASH)
    with pytest.raises(ContextError, match="holdings are as of 2026-10-23"):
        build_context(T, stale, quotes())


def test_no_plan_for_a_holiday() -> None:
    with pytest.raises(ContextError, match="not a trading day"):
        build_context(date(2026, 10, 26), initial_state(), quotes(date(2026, 10, 23)))


def test_held_stock_without_a_close_is_an_error() -> None:
    state = PortfolioState(as_of=T_MINUS_1, cash=0, holdings={"2330": 1000, "6488": 2000})
    with pytest.raises(ContextError, match=r"\['6488'\]"):
        build_context(T, state, quotes())
