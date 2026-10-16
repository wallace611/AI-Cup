"""DataPack -> PortfolioContext, on the spec's own example (DataPack_規格書_v4.3.md §3)."""

from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from conftest import FIXTURES, read_json
from dplan.datapack import (
    DataPack,
    DataPackError,
    check_datapack,
    context_from_datapack,
    price_differences,
)
from dplan.market_data import DailyQuotes, Quote

DAY = date(2026, 10, 28)


@pytest.fixture
def raw() -> dict[str, Any]:
    return read_json(FIXTURES / "datapack_TEAM_042_2026-10-28.json")


def quotes(day: date = date(2026, 10, 27), **closes: float) -> DailyQuotes:
    closes = closes or {"2330": 2585.0, "2383": 1500.0}  # 2383: a stock we could buy
    return DailyQuotes(
        date=day,
        fetched_at=datetime(2026, 10, 27, 19, 0, tzinfo=ZoneInfo("Asia/Taipei")),
        urls=[],
        quotes={t: Quote(close=c, volume=1000, value=round(c * 1000)) for t, c in closes.items()},
    )


def test_context_takes_holdings_cash_and_nav_from_the_pack(raw: dict[str, Any]) -> None:
    pack = DataPack.model_validate(raw)
    check_datapack(pack, DAY, "TEAM_042")
    context = context_from_datapack(pack, quotes())

    assert context.trade_date == DAY
    assert context.prev_nav == 999_795_141  # nav_tradable: the denominator for every weight
    assert context.cash == 135_237_741
    assert len(context.holdings) == 22 and context.holdings["2330"] == 73_000
    assert context.prev_close["2059"] == 13100.0  # held: the pack's close
    assert context.prev_close["2383"] == 1500.0  # not held: our exchange quotes


def test_day_one_pack_is_all_cash() -> None:
    pack = DataPack.model_validate(
        {
            "schema_version": "3.0", "doc_type": "DataPack", "team_id": "TEAM_042",
            "trade_date": "2026-10-27", "as_of_date": None,
            "generated_at": "2026-10-27T05:12:08+08:00", "missing": [],
            "prev_day_orders": {"outcome": "none", "void_reasons": [], "excluded_codes": []},
            "account": {"cash": 1e9, "cash_ratio_tradable": 1.0, "nav_tradable": 1e9,
                        "aum": 1e9, "receivable_cash": 0.0, "holdings_count": 0},
            "holdings": [],
            "compliance": {"violations": 0, "notices": 0, "incidents": []},
        }
    )  # fmt: skip
    check_datapack(pack, date(2026, 10, 27), "TEAM_042")
    context = context_from_datapack(pack, quotes(date(2026, 10, 23)))
    assert context.prev_nav == context.cash == 1_000_000_000 and context.holdings == {}


def test_unsettled_pack_is_refused(raw: dict[str, Any]) -> None:
    raw |= {"missing": ["prev_settlement"], "as_of_date": None, "account": None, "holdings": None}
    with pytest.raises(DataPackError, match="download it again later"):
        check_datapack(DataPack.model_validate(raw), DAY, "TEAM_042")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"trade_date": "2026-10-29"}, "for trade date 2026-10-29"),
        ({"team_id": "TEAM_999"}, "is for TEAM_999"),
        ({"as_of_date": "2026-10-26"}, "as of 2026-10-26, expected 2026-10-27"),
    ],
)
def test_pack_for_another_day_or_team_is_refused(
    raw: dict[str, Any], change: dict[str, str], message: str
) -> None:
    with pytest.raises(DataPackError, match=message):
        check_datapack(DataPack.model_validate(raw | change), DAY, "TEAM_042")


def test_receivable_shares_are_not_tradable(raw: dict[str, Any]) -> None:
    raw["holdings"].append(
        {"code": "6488", "shares": 0, "receivable_shares": 9913, "close_price": 1020.0,
         "tradable_weight": None}
    )  # fmt: skip
    context = context_from_datapack(DataPack.model_validate(raw), quotes())
    assert "6488" not in context.holdings


def test_quotes_must_be_of_the_previous_trading_day(raw: dict[str, Any]) -> None:
    with pytest.raises(DataPackError, match="previous close"):
        context_from_datapack(DataPack.model_validate(raw), quotes(date(2026, 10, 26)))


def test_price_mismatch_is_reported(raw: dict[str, Any]) -> None:
    pack = DataPack.model_validate(raw)
    assert price_differences(pack, quotes(**{"2330": 2580.0})) == {"2330": (2585.0, 2580.0)}
