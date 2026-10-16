"""Daily quotes for the universe from TWSE and TPEx after-hours data, plus the trading calendar.

Deterministic [code]: no LLM. Quotes are cached per market date under data/market/ so that a
re-run uses exactly the prices of the first run (and so that past runs can be audited).

The organizer fills every order at the day's average price (rules §六(五)), which is
`value / volume` from the same data; `Quote.avg_price` gives it for the ledger.

A universe stock missing from its exchange's data altogether (not listed yet under that code,
delisted, moved market) stops the run. Dry runs of past dates may pass `allow_unlisted=True`:
such stocks are then listed in `DailyQuotes.unlisted`, get no quote (so cannot be bought) and a
warning is issued. 3718 中光電投控, for example, only trades under that code from 2026-09.
"""

import json
import time
import warnings
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, ConfigDict, Field

from dplan.models import Stock, Universe
from dplan.models.dplan import Ticker
from dplan.paths import HOLIDAYS_PATH, MARKET_DIR

TWSE_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
TPEX_URL = "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes"
TAIPEI = ZoneInfo("Asia/Taipei")

DOWNLOAD_ATTEMPTS = 3
RETRY_WAIT_SECONDS = 3.0  # waits 3 s, then 6 s

_NO_TRADE = {"", "--", "---", "----"}


class MarketDataError(Exception):
    """Quotes for a date are missing or inconsistent (holiday, not yet published, bad data)."""


# --- Trading calendar --------------------------------------------------------------------------


def load_holidays(path: Path = HOLIDAYS_PATH) -> frozenset[date]:
    with path.open(encoding="utf-8") as f:
        return frozenset(date.fromisoformat(d) for d in json.load(f)["closed"])


def is_trading_day(day: date, holidays: frozenset[date] | None = None) -> bool:
    holidays = load_holidays() if holidays is None else holidays
    return day.weekday() < 5 and day not in holidays


def previous_trading_day(day: date, holidays: frozenset[date] | None = None) -> date:
    """The last trading day strictly before `day` (whose close the plan for `day` uses)."""
    holidays = load_holidays() if holidays is None else holidays
    prev = day - timedelta(days=1)
    while not is_trading_day(prev, holidays):
        prev -= timedelta(days=1)
    return prev


# --- Quotes ------------------------------------------------------------------------------------


class Quote(BaseModel):
    """One stock's trading on one day. Only stocks that traded have a Quote."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    close: float = Field(gt=0)
    volume: int = Field(gt=0)  # shares traded
    value: int = Field(gt=0)  # NTD traded

    @property
    def avg_price(self) -> float:
        """The organizer's fill price: the day's volume-weighted average price."""
        return self.value / self.volume


class DailyQuotes(BaseModel):
    """Quotes of every universe stock for one market date."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    date: date
    fetched_at: datetime
    urls: list[str]
    quotes: dict[Ticker, Quote]
    no_trade: list[Ticker] = Field(default_factory=list)  # in the universe, no trades that day
    unlisted: list[Ticker] = Field(default_factory=list)  # absent from the data (allow_unlisted)

    def closes(self) -> dict[str, float]:
        return {t: q.close for t, q in self.quotes.items()}


def _number(text: str) -> float | None:
    cleaned = text.strip().replace(",", "")
    return None if cleaned in _NO_TRADE else float(cleaned)


def _rows(
    raw: dict[str, Any], market: str, *, code: str, close: str, volume: str, value: str
) -> dict[str, Quote | None]:
    """Rows of every stock table in the response (TPEx splits off 管理股票 into its own table)."""
    rows: dict[str, Quote | None] = {}
    for table in raw.get("tables", []):
        fields: list[str] = table.get("fields") or []
        if fields[:1] != [code]:
            continue
        i_close, i_volume, i_value = (fields.index(f) for f in (close, volume, value))
        for row in table.get("data", []):
            price, shares, amount = (_number(row[i]) for i in (i_close, i_volume, i_value))
            traded = price is not None and shares and amount
            rows[row[0].strip()] = (
                Quote(close=price, volume=int(shares), value=int(amount)) if traded else None
            )
    if not rows:
        raise MarketDataError(f"{market}: no stock quotes (holiday or not yet published?)")
    return rows


def parse_twse(raw: dict[str, Any], day: date) -> dict[str, Quote | None]:
    """TWSE MI_INDEX (type=ALLBUT0999) -> {ticker: Quote, or None if it did not trade}."""
    if raw.get("stat") != "OK":
        raise MarketDataError(f"TWSE has no data for {day}: {raw.get('stat')}")
    if raw.get("date") != day.strftime("%Y%m%d"):
        raise MarketDataError(f"TWSE returned data for {raw.get('date')}, asked for {day}")
    return _rows(raw, "TWSE", code="證券代號", close="收盤價", volume="成交股數", value="成交金額")


def parse_tpex(raw: dict[str, Any], day: date) -> dict[str, Quote | None]:
    """TPEx dailyQuotes -> {ticker: Quote, or None if it did not trade}."""
    if str(raw.get("stat", "")).lower() != "ok":
        raise MarketDataError(f"TPEx has no data for {day}: {raw.get('stat')}")
    if raw.get("date") != day.strftime("%Y%m%d"):
        raise MarketDataError(f"TPEx returned data for {raw.get('date')}, asked for {day}")
    return _rows(raw, "TPEx", code="代號", close="收盤", volume="成交股數", value="成交金額(元)")


def collect_quotes(
    stocks: Iterable[Stock],
    twse: dict[str, Quote | None],
    tpex: dict[str, Quote | None],
    *,
    day: date,
    fetched_at: datetime,
    urls: list[str],
    allow_unlisted: bool = False,
) -> DailyQuotes:
    """Pick the universe out of both markets. A stock absent from its market's table is an error,
    unless `allow_unlisted` (dry runs only): then it goes to `unlisted`."""
    quotes: dict[str, Quote] = {}
    no_trade: list[str] = []
    absent: list[Stock] = []
    for stock in stocks:
        rows = twse if stock.market == "twse" else tpex
        if stock.ticker not in rows:
            absent.append(stock)
        elif (quote := rows[stock.ticker]) is None:
            no_trade.append(stock.ticker)
        else:
            quotes[stock.ticker] = quote
    if absent and not allow_unlisted:
        listed = ", ".join(f"{s.ticker} ({s.market})" for s in absent)
        raise MarketDataError(f"{day}: not in the exchange data at all: {listed}")
    return DailyQuotes(
        date=day,
        fetched_at=fetched_at,
        urls=urls,
        quotes=quotes,
        no_trade=sorted(no_trade),
        unlisted=sorted(s.ticker for s in absent),
    )


def _get_json(
    http: httpx.Client,
    url: str,
    query: dict[str, str],
    sleep: Callable[[float], None],
) -> tuple[dict[str, Any], str]:
    """GET a JSON page, retrying transient failures: a dropped connection, a timeout, a 5xx
    answer or a truncated body. A 4xx answer is not retried: asking again will not change it."""
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            response = http.get(url, params=query)
            response.raise_for_status()
            return response.json(), str(response.url)
        except httpx.HTTPStatusError as e:
            if e.response.status_code < 500:
                raise MarketDataError(f"download failed: {e}") from e
            error: Exception = e
        except (httpx.HTTPError, ValueError) as e:
            error = e
        if attempt == DOWNLOAD_ATTEMPTS:
            raise MarketDataError(
                f"download failed after {DOWNLOAD_ATTEMPTS} attempts: {error}"
            ) from error
        sleep(RETRY_WAIT_SECONDS * attempt)
    raise AssertionError("unreachable")


def fetch_daily_quotes(
    day: date,
    universe: Universe,
    client: httpx.Client | None = None,
    *,
    allow_unlisted: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> DailyQuotes:
    """Download both markets for `day`, retrying transient failures (see _get_json)."""
    params = {
        TWSE_URL: {"date": day.strftime("%Y%m%d"), "type": "ALLBUT0999", "response": "json"},
        TPEX_URL: {"date": day.strftime("%Y/%m/%d"), "response": "json"},
    }
    http = client or httpx.Client(
        timeout=30, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}
    )
    raw: dict[str, dict[str, Any]] = {}
    urls: list[str] = []
    try:
        for url, query in params.items():
            raw[url], fetched_url = _get_json(http, url, query, sleep)
            urls.append(fetched_url)
    finally:
        if client is None:
            http.close()
    return collect_quotes(
        universe.stocks,
        parse_twse(raw[TWSE_URL], day),
        parse_tpex(raw[TPEX_URL], day),
        day=day,
        fetched_at=datetime.now(TAIPEI).replace(microsecond=0),
        urls=urls,
        allow_unlisted=allow_unlisted,
    )


def quotes_path(day: date, market_dir: Path = MARKET_DIR) -> Path:
    return market_dir / f"{day.isoformat()}.json"


def get_daily_quotes(
    day: date,
    universe: Universe,
    *,
    refresh: bool = False,
    market_dir: Path = MARKET_DIR,
    client: httpx.Client | None = None,
    allow_unlisted: bool = False,
) -> DailyQuotes:
    """Cached quotes for `day`; downloads (and caches) them on the first call or with refresh.

    `allow_unlisted` is for dry runs of past dates only (see the module docstring). A cached day
    with unlisted stocks is refused without it too, so the cache never hides a missing stock.
    """
    path = quotes_path(day, market_dir)
    if path.exists() and not refresh:
        quotes = DailyQuotes.model_validate_json(path.read_text(encoding="utf-8"))
    else:
        quotes = fetch_daily_quotes(day, universe, client, allow_unlisted=allow_unlisted)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(quotes.model_dump_json(indent=2), encoding="utf-8")
    if quotes.unlisted:
        if not allow_unlisted:
            raise MarketDataError(f"{day}: not in the exchange data at all: {quotes.unlisted}")
        warnings.warn(
            f"{day}: {quotes.unlisted} not in the exchange data (not listed yet?); "
            "treated as having no quote (allow_unlisted)",
            stacklevel=2,
        )
    return quotes
