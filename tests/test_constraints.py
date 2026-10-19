"""ConstraintChecker: internal buffers, fees, early exits and retry feedback.

Uses the synthetic compliant 25-stock portfolio from conftest (3.8% each, cash 5%).
"""

from datetime import date

import pytest

from conftest import HELD, NEW, PRICE, make_context
from dplan.constraints import ConstraintResult, check_constraints
from dplan.core.active_share import EtfHoldings, conservative_active_share
from dplan.models import Decision, NoTradeDecision, PortfolioContext, Posture, load_universe
from dplan.orders import OrderGenerationError

UNIVERSE = load_universe()
INFERENCES = {"I1", "I2", "I3"}


def run(
    context: PortfolioContext,
    simple: list[tuple[str, str, float]] = (),  # type: ignore[assignment]
    *,
    decisions: list[Decision] | None = None,
    no_trade_decisions: list[NoTradeDecision] | None = None,
    intent: str = "hold",
    cash_range: tuple[float, float] = (0.03, 0.10),
    inference_ids: set[str] = INFERENCES,
    benchmarks: list[EtfHoldings] | None = None,
    include_fees: bool = True,
) -> ConstraintResult:
    """Build decisions from `simple` (ticker, action, weight) unless `decisions` is given;
    every holding without a decision goes to no_trade unless `no_trade_decisions` is given."""
    if decisions is None:
        decisions = [
            Decision(
                decision_id=f"D{i}",
                ticker=ticker,
                action=action,
                target_weight=weight,
                inference_refs=["I1"],
            )
            for i, (ticker, action, weight) in enumerate(simple, start=1)
        ]
    if no_trade_decisions is None:
        decided = {d.ticker for d in decisions}
        no_trade_decisions = [
            NoTradeDecision(ticker=t, reason_refs=["I3"])
            for t in context.holdings
            if t not in decided
        ]
    return check_constraints(
        Posture(net_exposure_intent=intent, target_cash_pct_range=cash_range),
        decisions,
        no_trade_decisions,
        context=context,
        universe=UNIVERSE,
        inference_ids=inference_ids,
        benchmarks=benchmarks,
        include_fees=include_fees,
    )


def blocking_ids(result: ConstraintResult) -> set[str]:
    return {f.rule_id for f in result.report.blocking()}


# --- Happy path --------------------------------------------------------------------------------


def test_compliant_add_passes_and_generates_the_order() -> None:
    result = run(make_context(), [(HELD[0], "ADD", 0.05)])
    assert result.passed, result.feedback()
    [order] = result.proposal.orders
    assert (order.ticker, order.side, order.shares) == (HELD[0], "BUY", 120_000)
    assert result.simulation is not None
    assert result.simulation.fees == 17_100  # 12,000,000 x 0.1425%
    assert result.feedback() == ""


# --- Internal buffers and fees -----------------------------------------------------------------


def test_internal_weight_buffer_is_stricter_than_the_rule() -> None:
    # 9.7% is legal (cap 10%) but above our 9.5% buffer.
    context = make_context(cash=150_000_000)
    result = run(context, [(HELD[0], "ADD", 0.097)], intent="increase", cash_range=(0.05, 0.20))
    assert blocking_ids(result) == {"WEIGHT_LIMIT"}
    assert "9.50% cap" in result.feedback()


def test_holding_count_limits() -> None:
    # 20 holdings is the internal minimum too (share counts are exact); 19 is not allowed.
    assert run(make_context(holdings={t: 380_000 for t in HELD[:20]})).passed
    nineteen = make_context(holdings={t: 400_000 for t in HELD[:19]})
    assert "HOLDING_COUNT" in blocking_ids(run(nineteen))


def test_fees_can_push_cash_below_the_declared_floor() -> None:
    # BUY 20,000,000 leaves exactly 3.00% cash before fees; 28,500 in fees makes it 2.997%.
    context = make_context()
    result = run(context, [(HELD[0], "ADD", 0.058)])
    assert blocking_ids(result) == {"CASH_TARGET"}
    without_fees = run(context, [(HELD[0], "ADD", 0.058)], include_fees=False)
    assert without_fees.passed


# --- Decision references -----------------------------------------------------------------------


def test_unknown_inference_reference() -> None:
    result = run(make_context(), inference_ids={"I1", "I2"})  # no_trade cites I3
    assert blocking_ids(result) == {"DECISION_REFS"}


def test_funding_for_unknown_decision() -> None:
    context = make_context()
    decisions = [
        Decision(
            decision_id="D1",
            ticker=HELD[0],
            action="TRIM",
            target_weight=0.03,
            inference_refs=["I1"],
            funding_for=["D9"],
        )
    ]
    no_trade = [NoTradeDecision(ticker=t, reason_refs=["I3"]) for t in HELD[1:]]
    result = run(context, decisions=decisions, no_trade_decisions=no_trade)
    assert "DECISION_REFS" in blocking_ids(result)


def test_duplicate_decision_ids() -> None:
    context = make_context()
    result = run(context, [(HELD[0], "ADD", 0.04), (HELD[1], "ADD", 0.04)])
    assert result.passed
    dup = [d.model_copy(update={"decision_id": "D1"}) for d in result.proposal.decisions]
    no_trade = list(result.proposal.no_trade_decisions)
    result = run(context, decisions=dup, no_trade_decisions=no_trade)
    assert "DECISION_REFS" in blocking_ids(result)


# --- Early exit and shared rules ---------------------------------------------------------------


def test_ticker_outside_universe_stops_before_orders() -> None:
    context = make_context(prev_close={t: PRICE for t in [*HELD, "9999"]})
    result = run(context, [("9999", "BUY", 0.01)])
    assert blocking_ids(result) == {"UNIVERSE"}
    assert result.proposal.orders == []
    assert result.simulation is None


def test_missing_coverage_is_reported() -> None:
    context = make_context()
    no_trade = [NoTradeDecision(ticker=t, reason_refs=["I3"]) for t in HELD[1:]]
    result = run(context, no_trade_decisions=no_trade)
    assert blocking_ids(result) == {"COVERAGE"}


def test_formula_contradicting_the_action_is_reported() -> None:
    # "ADD" to 2% while holding 3.8%: the formula sells, contradicting the action.
    result = run(make_context(), [(HELD[0], "ADD", 0.02)])
    assert "ORDER_DECISION" in blocking_ids(result)


def test_feedback_lists_every_blocking_violation() -> None:
    result = run(make_context(), intent="increase", cash_range=(0.06, 0.10))
    lines = result.feedback().splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("- [POSTURE_DIRECTION]")
    assert lines[1].startswith("- [CASH_TARGET]")


def test_odd_lot_holding_is_a_data_error() -> None:
    context = make_context(holdings={**{t: 380_000 for t in HELD}, HELD[0]: 380_500})
    with pytest.raises(OrderGenerationError):
        run(context, [(HELD[0], "TRIM", 0.02)])


# --- Active Share ------------------------------------------------------------------------------
# Our top 15 are the first 15 of HELD (all 3.8%; ties broken by ticker).


def etf(weights: dict[str, float]) -> EtfHoldings:
    return EtfHoldings(code="00981A", as_of=date(2026, 10, 23), weights=weights)


def test_copying_an_active_etf_blocks() -> None:
    clone = etf({t: 0.038 for t in HELD[:15]})
    result = run(make_context(), benchmarks=[clone])
    assert blocking_ids(result) == {"ACTIVE_SHARE"}


def test_active_share_between_15_and_25_percent_is_info_only() -> None:
    # 10 shared stocks plus 5 different, heavier ones (4.5%); the lowest variant (top 10 /
    # top 15, NAV / renormalized weights) is what counts.
    others = sorted(UNIVERSE.tickers - set(HELD) - {NEW})[:5]
    similar = etf({**{t: 0.038 for t in HELD[:10]}, **{t: 0.045 for t in others}})
    lowest = conservative_active_share({t: 0.038 for t in HELD}, similar.weights)
    assert 0.15 <= lowest < 0.25
    result = run(make_context(), benchmarks=[similar])
    assert result.passed
    [info] = result.report.by_rule("ACTIVE_SHARE")
    assert f"{lowest:.2%}" in info.message


def test_no_benchmark_data_is_reported_as_info() -> None:
    result = run(make_context(), benchmarks=[])
    assert result.passed
    assert result.report.by_rule("ACTIVE_SHARE")


def test_benchmarks_none_skips_active_share() -> None:
    assert not run(make_context(), benchmarks=None).report.by_rule("ACTIVE_SHARE")
