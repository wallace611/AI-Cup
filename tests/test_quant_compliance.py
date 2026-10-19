"""The quant plan under the shared portfolio rules: formula, holding count, cash, universe and
Active Share."""

from datetime import date

import pandas as pd

from dplan.core.active_share import EtfHoldings
from dplan.datapack import DataPack
from dplan.models import load_universe
from dplan.quant.basket import encode_weight
from dplan.quant.compliance import check_plan

UNIVERSE = load_universe()
CODES = sorted(UNIVERSE.tickers)
TRADE = date(2026, 10, 27)
NAV = 1_000_000_000


def pack(shares: dict[str, int], cash: float) -> DataPack:
    return DataPack.model_validate({
        "schema_version": "3.0", "doc_type": "DataPack", "team_id": "T",
        "trade_date": TRADE.isoformat(), "as_of_date": "2026-10-23",
        "generated_at": "2026-10-23T19:00:00+08:00", "missing": [],
        "prev_day_orders": {"outcome": "executed", "void_reasons": [], "excluded_codes": []},
        "account": {"cash": cash, "cash_ratio_tradable": cash / NAV, "nav_tradable": NAV,
                    "aum": NAV, "receivable_cash": 0, "holdings_count": len(shares)},
        "holdings": [{"code": c, "shares": s, "receivable_shares": 0, "close_price": 100.0,
                      "tradable_weight": s * 100.0 / NAV} for c, s in shares.items()],
        "compliance": {"violations": 0, "notices": 0, "incidents": []},
    })  # fmt: skip


def row(code: str, now: int, then: int) -> dict:
    weight = 0.0 if then == 0 else encode_weight(then, 100.0, NAV, 0.10)
    return {"code": code, "price": 100.0, "shares": now, "target_shares": then,
            "target_weight": weight}  # fmt: skip


def plan(*rows: dict) -> pd.DataFrame:
    columns = ["code", "price", "shares", "target_shares", "target_weight"]
    return pd.DataFrame(list(rows), columns=columns).set_index("code")


def check(p: pd.DataFrame, book: DataPack, benchmarks=()) -> set[str]:  # noqa: ANN001
    report = check_plan(p, book, trade_date=TRADE, intent="hold", universe=UNIVERSE,
                        benchmarks=list(benchmarks))  # fmt: skip
    return {f.rule_id for f in report.blocking()}


HELD = {c: 450_000 for c in CODES[:20]}  # 20 x 4.5%, cash 10%


def test_a_compliant_swap_passes() -> None:
    swap = plan(row(CODES[0], 450_000, 0), row(CODES[30], 0, 100_000))
    assert check(swap, pack(HELD, 1e8)) == set()


def test_weight_that_does_not_give_back_the_shares_is_rejected() -> None:
    bad = row(CODES[30], 0, 100_000) | {"target_weight": 0.0105}  # gives 105,000
    assert check(plan(bad), pack(HELD, 1e8)) == {"ORDER_FORMULA"}


def test_selling_below_twenty_holdings_is_caught() -> None:
    assert check(plan(row(CODES[0], 450_000, 0)), pack(HELD, 1e8)) == {"HOLDING_COUNT"}


def test_stock_outside_the_universe_is_caught() -> None:
    outside = "9999"
    assert outside not in UNIVERSE.tickers
    assert "UNIVERSE" in check(plan(row(outside, 0, 100_000)), pack(HELD, 1e8))


def test_active_share_too_close_to_an_etf_is_caught() -> None:
    twin = EtfHoldings(code="00000A", as_of=TRADE, weights=dict.fromkeys(CODES[:20], 0.045))
    assert check(plan(), pack(HELD, 1e8), [twin]) == {"ACTIVE_SHARE"}
