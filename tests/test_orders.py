"""OrderGenerationModule: official formula, skipping no-op decisions, odd lots, missing prices."""

from pathlib import Path

import pytest

from conftest import TEAM_042, make_context
from dplan.core.simulate import MissingPriceError
from dplan.models import Decision, load_dplan, load_portfolio_context
from dplan.orders import OrderGenerationError, generate_orders, target_shares
from dplan.validator.formula import official_target_shares

FIXTURE_CONTEXT = Path(__file__).parent / "fixtures" / "context_2026-10-27.json"


def decision(ticker: str, action: str, weight: float, decision_id: str = "D1") -> Decision:
    return Decision(
        decision_id=decision_id,
        ticker=ticker,
        action=action,
        target_weight=weight,
        inference_refs=["I1"],
    )


def test_target_shares_matches_team_042_derivations() -> None:
    assert target_shares(0.23, 102_000_000, 1480) == 15_000
    assert target_shares(0.045, 102_000_000, 42.5) == 108_000


def test_reproduces_team_042_orders() -> None:
    plan = load_dplan(TEAM_042)
    context = load_portfolio_context(FIXTURE_CONTEXT)
    orders = generate_orders(plan.decisions, context)
    simplified = [(o.ticker, o.side, o.shares, o.decision_ref) for o in orders]
    assert simplified == [(o.ticker, o.side, o.shares, o.decision_ref) for o in plan.orders]
    assert "floor(0.23×102,000,000 / 1480 / 1000)×1000 = 15,000" in orders[0].derivation_detail
    assert "SELL 2,000" in orders[0].derivation_detail


def test_decision_already_at_target_gives_no_order() -> None:
    context = make_context()  # 380,000 shares x 100 = 3.8%
    held = next(iter(context.holdings))
    assert generate_orders([decision(held, "ADD", 0.038)], context) == []


def test_sell_all_sells_everything() -> None:
    context = make_context()
    held = next(iter(context.holdings))
    [order] = generate_orders([decision(held, "SELL_ALL", 0)], context)
    assert (order.side, order.shares) == ("SELL", 380_000)


def test_odd_lot_holding_raises() -> None:
    context = make_context()
    held = next(iter(context.holdings))
    odd = make_context(holdings={**context.holdings, held: 380_500})
    with pytest.raises(OrderGenerationError):
        generate_orders([decision(held, "TRIM", 0.02)], odd)


def test_missing_price_raises() -> None:
    context = make_context()
    with pytest.raises(MissingPriceError):
        generate_orders([decision("2330", "BUY", 0.05)], context)


@pytest.mark.parametrize("price", [12.35, 42.5, 100.0, 588.0, 1480.0, 3333.33])
@pytest.mark.parametrize("weight", [0.001, 0.0123, 0.045, 0.0999, 0.23])
def test_agrees_with_the_validators_independent_formula(weight: float, price: float) -> None:
    assert target_shares(weight, 1_000_000_000, price) == official_target_shares(
        weight, 1_000_000_000, price
    )


def test_derivation_detail_fits_the_schema_limit() -> None:
    context = make_context(prev_close={"2330": 3333.33}, holdings={})
    [order] = generate_orders([decision("2330", "BUY", 0.2345)], context)
    assert len(order.derivation_detail or "") <= 300
