"""Offline tests of conditional four-arm Quant execution and failure transparency."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from dplan.quant.hold import HoldResult, HoldState
from evaluation.quant_system_study import (
    START_CAPITAL,
    Book,
    annual_returns,
    build_pack,
    clean_price,
    commit_observation_states,
    execute_batch,
    nav_at,
    score_nav,
    suppress_discretionary_trim,
)


def test_missing_price_cannot_be_forward_filled() -> None:
    book = Book(name="Q0", cash=90_000, holdings={"2330": 1000})
    with pytest.raises(ValueError, match="cannot mark held stock"):
        nav_at(book, pd.Series({"2330": np.nan}))


def test_missing_or_nonpositive_quote_not_executable() -> None:
    assert clean_price(None) is None
    assert clean_price(0) is None
    assert clean_price(float("nan")) is None
    assert clean_price(float("inf")) is None
    assert clean_price("100.5") == 100.5


def test_all_or_none_cash_capacity_void_no_changes() -> None:
    book = Book(name="Q0", cash=100_000)
    plan = pd.DataFrame(
        [{"order_shares": 2000, "shares": 0, "target_shares": 2000, "origin": "BUY"}],
        index=["2330"],
    )
    result = execute_batch(
        book, plan, when=date(2025, 6, 2),
        closes=pd.Series({"2330": 100.0}),
        amounts=pd.Series({"2330": 10_000_000.0}),
        prior_nav=100_000,
    )
    assert result["status"] == "VOID"
    assert book.cash == 100_000
    assert book.holdings == {}
    assert book.fills == []
    assert book.voids == 1


def test_all_or_none_liquidity_void() -> None:
    book = Book(name="Q0")
    plan = pd.DataFrame(
        [{"order_shares": 1000, "shares": 0, "target_shares": 1000, "origin": "BUY"}],
        index=["2330"],
    )
    result = execute_batch(
        book, plan, when=date(2025, 6, 2),
        closes=pd.Series({"2330": 100.0}),
        amounts=pd.Series({"2330": 1_000_000.0}),
        prior_nav=START_CAPITAL,
    )
    assert result["status"] == "VOID"
    assert "5%" in result["reason"]
    assert book.cash == START_CAPITAL


def test_filled_trade_book_nav_and_fees() -> None:
    book = Book(name="Q0")
    plan = pd.DataFrame(
        [{"order_shares": 1000, "shares": 0, "target_shares": 1000, "origin": "INITIAL_BUILD"}],
        index=["2330"],
    )
    result = execute_batch(
        book, plan, when=date(2025, 6, 2),
        closes=pd.Series({"2330": 100.0}),
        amounts=pd.Series({"2330": 10_000_000.0}),
        prior_nav=START_CAPITAL,
    )
    assert result["status"] == "FILLED"
    assert book.holdings == {"2330": 1000}
    assert book.cash == pytest.approx(START_CAPITAL - 100_000 - 143)
    assert nav_at(book, pd.Series({"2330": 100.0})) == pytest.approx(
        START_CAPITAL - 143
    )


def test_sell_all_position_and_tax() -> None:
    book = Book(name="Q0", cash=500_000, holdings={"2330": 1000})
    plan = pd.DataFrame(
        [{"order_shares": -1000, "shares": 1000, "target_shares": 0, "origin": "SELL"}],
        index=["2330"],
    )
    result = execute_batch(
        book, plan, when=date(2025, 6, 2),
        closes=pd.Series({"2330": 100.0}),
        amounts=pd.Series({"2330": 10_000_000.0}),
        prior_nav=600_000,
    )
    assert result["status"] == "FILLED"
    assert book.holdings == {}
    assert result["cost"] == pytest.approx(443)


def test_trim_shadow_only_changes_review_risk_status() -> None:
    original = HoldResult(
        signals=pd.DataFrame(
            {"status": ["REVIEW_RISK", "REVIEW_SELL", "HOLD"]},
            index=["2330", "3008", "2451"],
        ),
        state=HoldState(
            version="test", team_id="test", as_of_date=date(2025, 6, 2)
        ),
        quality={"ledger": "OK"},
    )
    ablated = suppress_discretionary_trim(original)
    assert ablated.signals.loc["2330", "status"] == "HOLD"
    assert ablated.signals.loc["3008", "status"] == "REVIEW_SELL"
    assert ablated.signals.loc["2451", "status"] == "HOLD"
    assert original.signals.loc["2330", "status"] == "REVIEW_RISK"
    assert ablated.state is original.state


def test_synthetic_pack_round_trip() -> None:
    book = Book(name="Q0", cash=500_000, holdings={"2330": 1000})
    pack = build_pack(
        book,
        as_of=date(2025, 6, 2),
        trade_date=date(2025, 6, 3),
        prices=pd.Series({"2330": 100}),
    )
    assert pack.account.nav_tradable == 600_000
    assert pack.account.holdings_count == 1
    assert pack.holdings[0].tradable_weight == pytest.approx(1 / 6)
    assert pack.as_of_date is None


def test_metrics_refuse_incomplete_series() -> None:
    rows = [{"date": "2025-01-02", "nav": START_CAPITAL}]
    assert score_nav(rows, full_length=200)["status"] == "INCOMPLETE"


def test_annual_returns_uses_previous_year_close() -> None:
    rows = [
        {"date": "2024-12-30", "nav": 1_100_000_000},
        {"date": "2025-01-10", "nav": 1_155_000_000},
    ]
    assert annual_returns(rows) == pytest.approx({"2024": 0.1, "2025": 0.05})


def test_initial_build_void_retries_without_fabricating_holding_state() -> None:
    book = Book(name="Q0")
    placeholder = object()
    states = {"hold": placeholder, "trim": placeholder, "sell": placeholder, "swap": placeholder}
    commit_observation_states(book, states, initial=True, fill_status="VOID")
    assert all(x is None for x in book.states.values())
    assert book.startup_retries == 1
    assert book.holdings == {}
    commit_observation_states(book, states, initial=True, fill_status="FILLED")
    assert book.states["swap"] is placeholder


def test_later_void_keeps_observation_state_but_not_trades() -> None:
    book = Book(name="Q1_no_opportunity_swap")
    book.states["swap"] = object()
    next_states = {"hold": object(), "trim": object(), "sell": object(), "swap": object()}
    commit_observation_states(book, next_states, initial=False, fill_status="VOID")
    assert book.states is next_states
    assert not book.holdings


def test_prior_day_liquidity_proxy_is_explicitly_optimistic() -> None:
    plan = pd.DataFrame(
        [{"order_shares": 1000, "shares": 0, "target_shares": 1000, "origin": "BUY"}],
        index=["2330"],
    )
    args = {
        "plan": plan,
        "when": date(2025, 6, 2),
        "closes": pd.Series({"2330": 100.0}),
        "amounts": pd.Series({"2330": 1_000_000.0}),
        "prior_closes": pd.Series({"2330": 100.0}),
        "prior_amounts": pd.Series({"2330": 10_000_000.0}),
        "prior_nav": START_CAPITAL,
    }
    strict = Book(name="Q0")
    assert execute_batch(strict, capacity_model="trade_day_strict", **args)["status"] == "VOID"
    assert strict.holdings == {}

    proxy = Book(name="Q0")
    result = execute_batch(proxy, capacity_model="t1_rule_proxy", **args)
    assert result["status"] == "FILLED"
    assert result["liquidity_stress"] == ["2330"]
    assert proxy.fills[-1]["Tday_5pct_stress"] is True


def test_prior_day_capacity_does_not_allow_impossible_trade() -> None:
    plan = pd.DataFrame(
        [{"order_shares": 1000, "shares": 0, "target_shares": 1000, "origin": "BUY"}],
        index=["2330"],
    )
    book = Book(name="Q0")
    result = execute_batch(
        book, plan, when=date(2025, 6, 2), prior_nav=START_CAPITAL,
        closes=pd.Series({"2330": 100.0}),
        amounts=pd.Series({"2330": 40_000.0}),
        prior_closes=pd.Series({"2330": 100.0}),
        prior_amounts=pd.Series({"2330": 10_000_000.0}),
        capacity_model="t1_rule_proxy",
    )
    assert result["status"] == "VOID"
    assert ">100%" in result["reason"]
    assert book.holdings == {}


def test_prior_day_capacity_still_caps_at_five_percent() -> None:
    plan = pd.DataFrame(
        [{"order_shares": 1000, "shares": 0, "target_shares": 1000, "origin": "BUY"}],
        index=["2330"],
    )
    book = Book(name="Q0")
    result = execute_batch(
        book, plan, when=date(2025, 6, 2), prior_nav=START_CAPITAL,
        closes=pd.Series({"2330": 100.0}),
        amounts=pd.Series({"2330": 10_000_000.0}),
        prior_closes=pd.Series({"2330": 100.0}),
        prior_amounts=pd.Series({"2330": 1_000_000.0}),
        capacity_model="t1_rule_proxy",
    )
    assert result["status"] == "VOID"
    assert ">5% T-1" in result["reason"]
    assert book.holdings == {}


def test_synthetic_datapack_does_not_lie_about_voided_orders() -> None:
    book = Book(name="Q0")
    book.rows.append({
        "fill_status": "VOID", "void_reason": "trade day amount unavailable",
    })
    p = build_pack(
        book, as_of=date(2025, 6, 2),
        trade_date=date(2025, 6, 3),
        prices=pd.Series({"2330": 100}),
    )
    assert p.prev_day_orders.outcome == "voided"
    assert p.prev_day_orders.void_reasons == ["trade day amount unavailable"]
    assert p.as_of_date is None


def test_capacity_audit_identifies_failing_sell_origin_and_ratio() -> None:
    """A blocked risk exit is visibly different from a BUY allocation failure."""
    book = Book(name="Q0", cash=500_000, holdings={"3081": 10_000})
    plan = pd.DataFrame(
        [{
            "order_shares": -10_000, "shares": 10_000, "target_shares": 0,
            "origin": "RISK_EXIT",
        }],
        index=["3081"],
    )
    result = execute_batch(
        book, plan, when=date(2025, 6, 2), prior_nav=1_500_000,
        closes=pd.Series({"3081": 100.0}),
        amounts=pd.Series({"3081": 10_000_000.0}),
        prior_closes=pd.Series({"3081": 100.0}),
        prior_amounts=pd.Series({"3081": 1_000_000.0}),
        capacity_model="t1_rule_proxy",
    )
    assert result["status"] == "VOID"
    assert book.holdings == {"3081": 10_000}
    assert len(book.attempts) == 1
    attempt = book.attempts[0]
    assert attempt["side"] == "SELL"
    assert attempt["origin"] == "RISK_EXIT"
    assert attempt["ticker"] == "3081"
    assert attempt["t1_over_5pct"] is True
    assert attempt["t1_participation"] == pytest.approx(1.0)
    assert attempt["batch_status"] == "VOID"


def test_capacity_audit_records_only_stressed_orders() -> None:
    book = Book(name="Q0")
    plan = pd.DataFrame(
        [{
            "order_shares": 1000, "shares": 0, "target_shares": 1000,
            "origin": "INITIAL_BUILD",
        }],
        index=["2330"],
    )
    result = execute_batch(
        book, plan, when=date(2025, 6, 2), prior_nav=START_CAPITAL,
        closes=pd.Series({"2330": 100.0}),
        amounts=pd.Series({"2330": 10_000_000.0}),
        prior_closes=pd.Series({"2330": 100.0}),
        prior_amounts=pd.Series({"2330": 10_000_000.0}),
        capacity_model="t1_rule_proxy",
    )
    assert result["status"] == "FILLED"
    assert book.attempts == []
