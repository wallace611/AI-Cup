"""The organizer's DataPack: our settled holdings, cash and NAV.

Spec: docs/rules/DataPack_規格書_v4.3.md.

Downloaded by hand from the participant backend (文件繳交 → 下載資料包) before each run. It is
the source of truth for what we hold: shares to sell must never exceed `holdings[].shares`.
`context_from_datapack` turns it into the PortfolioContext every later stage reads, taking the
closes of stocks we do not hold (needed for buys) from our own T-1 quotes.
"""

import json
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from dplan.market_data import DailyQuotes, previous_trading_day
from dplan.models import PortfolioContext


class DataPackError(Exception):
    """The DataPack cannot be used for this trade date (not settled yet, wrong day, ...)."""


class PrevDayOrders(BaseModel):
    outcome: Literal["none", "unknown", "voided", "executed"]
    void_reasons: list[str]
    excluded_codes: list[str]


class Account(BaseModel):
    cash: float
    cash_ratio_tradable: float | None
    nav_tradable: float
    aum: float
    receivable_cash: float
    holdings_count: int


class Holding(BaseModel):
    code: str
    shares: int
    receivable_shares: int
    close_price: float | None
    tradable_weight: float | None


class Incident(BaseModel):
    date: date
    check_code: str
    status: Literal["warn", "fail"]
    message: str


class Compliance(BaseModel):
    violations: int
    notices: int
    incidents: list[Incident]


class DataPack(BaseModel):
    """Fields as in the spec §2. Unknown fields are kept out of our way, not rejected."""

    model_config = ConfigDict(extra="ignore")

    schema_version: str
    doc_type: Literal["DataPack"]
    team_id: str
    trade_date: date
    as_of_date: date | None
    generated_at: datetime
    missing: list[str]
    prev_day_orders: PrevDayOrders
    account: Account | None
    holdings: list[Holding] | None
    compliance: Compliance


def load_datapack(path: Path) -> DataPack:
    with path.open(encoding="utf-8") as f:
        return DataPack.model_validate(json.load(f))


def check_datapack(pack: DataPack, trade_date: date, team_id: str) -> None:
    """Raise DataPackError unless the pack is the settled state for planning `trade_date`."""
    if pack.team_id != team_id:
        raise DataPackError(f"DataPack is for {pack.team_id}, settings say {team_id}")
    if pack.trade_date != trade_date:
        raise DataPackError(f"DataPack is for trade date {pack.trade_date}, not {trade_date}")
    if "prev_settlement" in pack.missing or pack.account is None or pack.holdings is None:
        raise DataPackError(
            "the previous day is not settled yet (missing prev_settlement); download it again later"
        )
    expected = previous_trading_day(trade_date)
    first_day = pack.as_of_date is None and not pack.holdings
    if not first_day and pack.as_of_date != expected:
        raise DataPackError(f"DataPack holdings are as of {pack.as_of_date}, expected {expected}")


def context_from_datapack(pack: DataPack, quotes: DailyQuotes) -> PortfolioContext:
    """The PortfolioContext for pack.trade_date. Call check_datapack first.

    Holdings, cash and NAV come from the pack (the system's settlement). Held stocks are priced
    at the pack's close_price; every other stock at our T-1 quotes, which must be of the same day.
    Receivable shares (stock dividends) cannot be traded and are left out, as the organizer does.
    """
    assert pack.account is not None and pack.holdings is not None
    if quotes.date != previous_trading_day(pack.trade_date):
        raise DataPackError(f"quotes are of {quotes.date}, the pack needs the previous close")

    holdings = {h.code: h.shares for h in pack.holdings if h.shares > 0}
    prev_close = quotes.closes()
    for h in pack.holdings:
        if h.shares <= 0:
            continue
        if h.close_price is None:
            if h.code not in prev_close:
                raise DataPackError(f"{h.code} has no close price in the DataPack or the quotes")
        else:
            prev_close[h.code] = h.close_price
    return PortfolioContext(
        trade_date=pack.trade_date,
        prev_nav=round(pack.account.nav_tradable),
        cash=round(pack.account.cash),
        holdings=holdings,
        prev_close=prev_close,
    )


def price_differences(pack: DataPack, quotes: DailyQuotes) -> dict[str, tuple[float, float]]:
    """{code: (pack close, our close)} where they disagree: a sign that one source is off."""
    ours = quotes.closes()
    return {
        h.code: (h.close_price, ours[h.code])
        for h in pack.holdings or []
        if h.close_price is not None and h.code in ours and abs(h.close_price - ours[h.code]) > 1e-6
    }
