"""Trading calendar and TWSE / TPEx quote parsing, on trimmed real responses of 2026-10-14."""

import copy
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from conftest import FIXTURES, read_json
from dplan.market_data import (
    TWSE_URL,
    MarketDataError,
    collect_quotes,
    fetch_daily_quotes,
    get_daily_quotes,
    is_trading_day,
    parse_tpex,
    parse_twse,
    previous_trading_day,
)
from dplan.models import load_universe

DAY = date(2026, 10, 14)
NOW = datetime(2026, 10, 14, 19, 40, tzinfo=ZoneInfo("Asia/Taipei"))
TICKERS = {"2330", "2317", "2454", "5274", "6488"}


@pytest.fixture
def twse() -> dict[str, Any]:
    return read_json(FIXTURES / "twse_MI_INDEX_2026-10-14.json")


@pytest.fixture
def tpex() -> dict[str, Any]:
    return read_json(FIXTURES / "tpex_dailyQuotes_2026-10-14.json")


def stocks(tickers: set[str] = TICKERS) -> list[Any]:
    return [s for s in load_universe().stocks if s.ticker in tickers]


# --- Calendar ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2026, 10, 15), date(2026, 10, 14)),  # plain weekday
        (date(2026, 10, 19), date(2026, 10, 16)),  # Monday -> Friday
        (date(2026, 10, 12), date(2026, 10, 8)),  # 10/9 (Fri) is the National Day holiday
        (date(2026, 10, 27), date(2026, 10, 23)),  # first competition day: 10/26 is a holiday
    ],
)
def test_previous_trading_day(day: date, expected: date) -> None:
    assert previous_trading_day(day) == expected


def test_competition_days() -> None:
    assert not is_trading_day(date(2026, 10, 26))
    assert is_trading_day(date(2026, 10, 27)) and is_trading_day(date(2026, 11, 27))


# --- Parsing -----------------------------------------------------------------------------------


def test_parse_twse(twse: dict[str, Any]) -> None:
    rows = parse_twse(twse, DAY)
    tsmc = rows["2330"]
    assert tsmc is not None
    assert tsmc.close == 2490.0  # "2,490.00"
    assert (tsmc.volume, tsmc.value) == (28_111_940, 70_485_890_790)
    assert rows["00625K"] is None  # close "--": no trades


def test_parse_tpex(tpex: dict[str, Any]) -> None:
    rows = parse_tpex(tpex, DAY)
    aspeed = rows["5274"]
    assert aspeed is not None and aspeed.close == 17500.0
    assert round(aspeed.avg_price, 2) == 17994.06  # matches TPEx's own 均價 column
    assert rows["2064"] is None  # close " ---"


@pytest.mark.parametrize("parse", [parse_twse, parse_tpex])
def test_wrong_date_is_refused(parse: Any, twse: dict[str, Any], tpex: dict[str, Any]) -> None:
    raw = twse if parse is parse_twse else tpex
    with pytest.raises(MarketDataError, match="asked for 2026-10-13"):
        parse(raw, date(2026, 10, 13))


def test_holiday_responses_are_refused(tpex: dict[str, Any]) -> None:
    twse_holiday = {"stat": "很抱歉，沒有符合條件的資料!", "tables": []}
    with pytest.raises(MarketDataError, match="TWSE has no data"):
        parse_twse(twse_holiday, DAY)
    tpex_holiday = copy.deepcopy(tpex)  # TPEx answers "ok" with empty tables on holidays
    for table in tpex_holiday["tables"]:
        table["data"] = []
    with pytest.raises(MarketDataError, match="no stock quotes"):
        parse_tpex(tpex_holiday, DAY)


def test_collect_quotes_picks_each_stock_from_its_market(
    twse: dict[str, Any], tpex: dict[str, Any]
) -> None:
    quotes = collect_quotes(
        stocks(), parse_twse(twse, DAY), parse_tpex(tpex, DAY), day=DAY, fetched_at=NOW, urls=[]
    )
    assert set(quotes.quotes) == TICKERS and quotes.no_trade == []
    assert quotes.closes()["6488"] == 1020.0


def test_collect_quotes_lists_stocks_without_trades(
    twse: dict[str, Any], tpex: dict[str, Any]
) -> None:
    rows = parse_twse(twse, DAY) | {"2317": None}
    quotes = collect_quotes(stocks(), rows, parse_tpex(tpex, DAY), day=DAY, fetched_at=NOW, urls=[])
    assert quotes.no_trade == ["2317"] and "2317" not in quotes.closes()


def test_stock_missing_from_its_market_is_an_error(
    twse: dict[str, Any], tpex: dict[str, Any]
) -> None:
    rows = parse_twse(twse, DAY)
    del rows["2454"]
    with pytest.raises(MarketDataError, match="2454"):
        collect_quotes(stocks(), rows, parse_tpex(tpex, DAY), day=DAY, fetched_at=NOW, urls=[])


# --- Download and cache ------------------------------------------------------------------------


def fake_exchange(twse: dict[str, Any], tpex: dict[str, Any], calls: list[str]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        url = str(request.url.copy_with(query=None))
        return httpx.Response(200, json=twse if url == TWSE_URL else tpex)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_quotes_are_downloaded_once_then_cached(
    tmp_path: Path, twse: dict[str, Any], tpex: dict[str, Any]
) -> None:
    universe = load_universe().model_copy(update={"stocks": stocks()})
    calls: list[str] = []
    client = fake_exchange(twse, tpex, calls)

    first = get_daily_quotes(DAY, universe, market_dir=tmp_path, client=client)
    assert len(calls) == 2 and (tmp_path / "2026-10-14.json").exists()
    assert any("date=20261014" in u for u in first.urls)

    again = get_daily_quotes(DAY, universe, market_dir=tmp_path, client=client)
    assert len(calls) == 2  # served from the cache
    assert again == first

    get_daily_quotes(DAY, universe, market_dir=tmp_path, client=client, refresh=True)
    assert len(calls) == 4


def test_nothing_is_cached_when_a_market_fails(
    tmp_path: Path, twse: dict[str, Any], tpex: dict[str, Any]
) -> None:
    universe = load_universe().model_copy(update={"stocks": stocks()})
    client = fake_exchange(twse, {"stat": "ok", "date": "20261014", "tables": []}, [])
    with pytest.raises(MarketDataError):
        get_daily_quotes(DAY, universe, market_dir=tmp_path, client=client)
    assert not any(tmp_path.iterdir())


# --- Stocks missing from the exchange data (dry runs of past dates only) -----------------------


def test_missing_stock_is_skipped_only_with_the_flag(
    twse: dict[str, Any], tpex: dict[str, Any]
) -> None:
    rows = parse_twse(twse, DAY)
    del rows["2454"]  # as if 2454 were not listed yet that day
    quotes = collect_quotes(
        stocks(), rows, parse_tpex(tpex, DAY), day=DAY, fetched_at=NOW, urls=[],
        allow_unlisted=True,
    )  # fmt: skip
    assert quotes.unlisted == ["2454"]
    assert "2454" not in quotes.closes()  # no quote: cannot be bought


def test_cached_day_with_unlisted_stocks_warns_or_fails(
    tmp_path: Path, twse: dict[str, Any], tpex: dict[str, Any]
) -> None:
    del_2454 = {**twse, "tables": [dict(t) for t in twse["tables"]]}
    for table in del_2454["tables"]:
        table["data"] = [row for row in table.get("data", []) if row[:1] != ["2454"]]
    universe = load_universe().model_copy(update={"stocks": stocks()})
    client = fake_exchange(del_2454, tpex, [])

    with pytest.raises(MarketDataError, match="2454"):  # competition: no flag, stop
        get_daily_quotes(DAY, universe, market_dir=tmp_path, client=client)
    with pytest.warns(UserWarning, match="2454"):  # dry run: skip it, loudly
        get_daily_quotes(DAY, universe, market_dir=tmp_path, client=client, allow_unlisted=True)
    with pytest.raises(MarketDataError, match="2454"):  # the cache does not hide it later
        get_daily_quotes(DAY, universe, market_dir=tmp_path, client=client)


# --- Retrying downloads ------------------------------------------------------------------------


def flaky_exchange(
    twse: dict[str, Any], tpex: dict[str, Any], failures: list[Exception | int]
) -> tuple[httpx.Client, list[str]]:
    """Serves the fixtures, but first answers with each queued failure (an exception to raise or
    an HTTP status code)."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if failures:
            failure = failures.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return httpx.Response(failure)
        url = str(request.url.copy_with(query=None))
        return httpx.Response(200, json=twse if url == TWSE_URL else tpex)

    return httpx.Client(transport=httpx.MockTransport(handler)), calls


def test_transient_failures_are_retried(twse: dict[str, Any], tpex: dict[str, Any]) -> None:
    dropped = httpx.RemoteProtocolError("peer closed connection without sending complete body")
    client, calls = flaky_exchange(twse, tpex, [dropped, 503])
    waits: list[float] = []
    universe = load_universe().model_copy(update={"stocks": stocks()})
    quotes = fetch_daily_quotes(DAY, universe, client, sleep=waits.append)
    assert set(quotes.quotes) == TICKERS
    assert len(calls) == 4  # TWSE: dropped, 503, ok; then TPEx: ok
    assert waits == [3.0, 6.0]  # longer each time


def test_gives_up_after_the_last_attempt(twse: dict[str, Any], tpex: dict[str, Any]) -> None:
    dropped = httpx.RemoteProtocolError("peer closed connection")
    client, calls = flaky_exchange(twse, tpex, [dropped] * 3)
    universe = load_universe().model_copy(update={"stocks": stocks()})
    with pytest.raises(MarketDataError, match="after 3 attempts"):
        fetch_daily_quotes(DAY, universe, client, sleep=lambda _: None)
    assert len(calls) == 3


def test_client_errors_are_not_retried(twse: dict[str, Any], tpex: dict[str, Any]) -> None:
    client, calls = flaky_exchange(twse, tpex, [404])
    universe = load_universe().model_copy(update={"stocks": stocks()})
    with pytest.raises(MarketDataError, match="404"):
        fetch_daily_quotes(DAY, universe, client, sleep=lambda _: None)
    assert len(calls) == 1
