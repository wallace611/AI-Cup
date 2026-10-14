"""Portfolio-level Validator rules (need the T-1 portfolio context).

Fixture tests use tests/fixtures/context_2026-10-27.json, derived from the organizer's notes:
prev NAV 102,000,000 and cash 6,475,000 reproduce TEAM_043's "net buy +2.65M, cash 3.75%"
and make TEAM_042's funding_for gap real. 2317/2412 share counts and prices are illustrative.
The fixtures are excerpts (3 holdings), so HOLDING_COUNT is skipped for them.

Every other rule is tested on a synthetic, fully compliant 25-stock portfolio.
"""

import copy
import math
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from conftest import TEAM_042, TEAM_043
from dplan.core.simulate import MissingPriceError
from dplan.models import PortfolioContext, load_portfolio_context, load_universe
from dplan.validator import ValidationReport, validate, validate_file

FIXTURE_CONTEXT = Path(__file__).parent / "fixtures" / "context_2026-10-27.json"

# --- Fixtures ----------------------------------------------------------------------------------


def test_team_042_with_context_is_clean() -> None:
    context = load_portfolio_context(FIXTURE_CONTEXT)
    report = validate_file(TEAM_042, context=context, skip={"HOLDING_COUNT"})
    assert report.clean, report.summary()


def test_team_043_with_context_has_the_three_documented_defects() -> None:
    context = load_portfolio_context(FIXTURE_CONTEXT)
    report = validate_file(TEAM_043, context=context, skip={"HOLDING_COUNT"})
    assert sorted((f.rule_id, f.severity.value) for f in report.blocking()) == [
        ("CASH_TARGET", "WARN"),
        ("ORDER_FORMULA", "WARN"),
        ("POSTURE_DIRECTION", "WARN"),
        ("REF_ORPHAN", "REJECT"),
    ]
    assert "-3,000" in report.by_rule("ORDER_FORMULA")[0].message
    assert "-2,000" in report.by_rule("ORDER_FORMULA")[0].message
    assert "+2,650,000" in report.by_rule("POSTURE_DIRECTION")[0].message
    assert "3.75%" in report.by_rule("CASH_TARGET")[0].message


def test_fixture_excerpts_fail_holding_count() -> None:
    context = load_portfolio_context(FIXTURE_CONTEXT)
    assert validate_file(TEAM_042, context=context).by_rule("HOLDING_COUNT")


# --- Synthetic compliant portfolio -------------------------------------------------------------
# NAV 1,000,000,000; 25 stocks at 100 NTD x 380,000 shares = 3.8% each; cash 50,000,000 = 5%.

NAV = 1_000_000_000
PRICE = 100.0
_CANDIDATES = sorted(load_universe().tickers - {"2330"})
HELD = _CANDIDATES[:25]
NEW = _CANDIDATES[25]  # a universe stock we do not hold


def make_context(**overrides: Any) -> PortfolioContext:
    fields: dict[str, Any] = {
        "trade_date": date(2026, 10, 27),
        "prev_nav": NAV,
        "cash": 50_000_000,
        "holdings": {t: 380_000 for t in HELD},
        "prev_close": {t: PRICE for t in [*HELD, NEW]},
    }
    fields.update(overrides)
    return PortfolioContext(**fields)


def make_plan(
    template: dict[str, Any],
    context: PortfolioContext,
    decisions: list[tuple[str, str, float]] = (),  # type: ignore[assignment]
    *,
    intent: str = "hold",
    cash_range: tuple[float, float] = (0.03, 0.10),
    funding_for: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Build a plan whose orders follow the official formula; unlisted holdings are no_trade."""
    raw = copy.deepcopy(template)
    raw["decisions"], raw["orders"] = [], []
    for i, (ticker, action, weight) in enumerate(decisions, start=1):
        decision_id = f"D{i}"
        decision: dict[str, Any] = {
            "decision_id": decision_id,
            "ticker": ticker,
            "action": action,
            "target_weight": weight,
            "inference_refs": ["I1"],
        }
        if funding_for and decision_id in funding_for:
            decision["funding_for"] = funding_for[decision_id]
        raw["decisions"].append(decision)
        price = context.prev_close[ticker]
        target = math.floor(weight * context.prev_nav / price / 1000) * 1000
        delta = target - context.holdings.get(ticker, 0)
        if delta:
            side = "BUY" if delta > 0 else "SELL"
            order = {"ticker": ticker, "side": side, "shares": abs(delta)}
            raw["orders"].append({**order, "decision_ref": decision_id})
    decided = {d["ticker"] for d in raw["decisions"]}
    raw["no_trade_decisions"] = [
        {"ticker": t, "reason_refs": ["I3"]} for t in context.holdings if t not in decided
    ]
    raw["market_view"]["posture"] = {
        "net_exposure_intent": intent,
        "target_cash_pct_range": list(cash_range),
    }
    return raw


def blocking_ids(report: ValidationReport) -> set[str]:
    return {f.rule_id for f in report.blocking()}


def check(raw: dict[str, Any], context: PortfolioContext) -> ValidationReport:
    return validate(raw, context=context)


def test_synthetic_baseline_is_clean(raw_042: dict[str, Any]) -> None:
    context = make_context()
    report = check(make_plan(raw_042, context), context)
    assert report.clean, report.summary()


def test_formula_compliant_add_is_clean(raw_042: dict[str, Any]) -> None:
    context = make_context()
    raw = make_plan(raw_042, context, [(HELD[0], "ADD", 0.05)])  # BUY 120,000 = 1.2% NAV
    assert check(raw, context).clean


# --- ORDER_FORMULA / OVERSELL ------------------------------------------------------------------


def test_order_formula_mismatch(raw_042: dict[str, Any]) -> None:
    context = make_context()
    raw = make_plan(raw_042, context, [(HELD[0], "ADD", 0.05)])
    raw["orders"][0]["shares"] += 1000
    assert blocking_ids(check(raw, context)) == {"ORDER_FORMULA"}


def test_decision_without_its_order(raw_042: dict[str, Any]) -> None:
    context = make_context()
    raw = make_plan(raw_042, context, [(HELD[0], "ADD", 0.05)])
    raw["orders"] = []
    assert blocking_ids(check(raw, context)) == {"ORDER_FORMULA"}


def test_oversell(raw_042: dict[str, Any]) -> None:
    context = make_context()
    raw = make_plan(raw_042, context, [(HELD[0], "TRIM", 0.01)], intent="reduce")
    raw["orders"][0]["shares"] = 400_000  # holds 380,000
    assert blocking_ids(check(raw, context)) == {"OVERSELL", "ORDER_FORMULA"}


# --- ACTION_STATE / COVERAGE / UNIVERSE --------------------------------------------------------


def test_buy_on_a_held_stock(raw_042: dict[str, Any]) -> None:
    context = make_context()
    raw = make_plan(raw_042, context, [(HELD[0], "BUY", 0.038)])  # no order: already at target
    assert blocking_ids(check(raw, context)) == {"ACTION_STATE"}


def test_add_on_a_stock_not_held(raw_042: dict[str, Any]) -> None:
    context = make_context()
    raw = make_plan(raw_042, context, [(NEW, "ADD", 0.01)])
    assert blocking_ids(check(raw, context)) == {"ACTION_STATE"}


def test_no_trade_on_a_stock_not_held(raw_042: dict[str, Any]) -> None:
    context = make_context()
    raw = make_plan(raw_042, context)
    raw["no_trade_decisions"].append({"ticker": NEW, "reason_refs": ["I3"]})
    assert blocking_ids(check(raw, context)) == {"ACTION_STATE"}


def test_holding_missing_from_both_lists(raw_042: dict[str, Any]) -> None:
    context = make_context()
    raw = make_plan(raw_042, context)
    dropped = raw["no_trade_decisions"].pop()
    report = check(raw, context)
    assert blocking_ids(report) == {"COVERAGE"}
    assert dropped["ticker"] in report.by_rule("COVERAGE")[0].message


def test_ticker_outside_universe(raw_042: dict[str, Any]) -> None:
    context = make_context(prev_close={t: PRICE for t in [*HELD, "9999"]})
    raw = make_plan(raw_042, context, [("9999", "BUY", 0.01)])
    assert blocking_ids(check(raw, context)) == {"UNIVERSE"}


# --- POSTURE_DIRECTION / CASH_TARGET / FUNDING_GAP ---------------------------------------------


def test_increase_without_net_buying(raw_042: dict[str, Any]) -> None:
    context = make_context()
    raw = make_plan(raw_042, context, intent="increase")
    assert blocking_ids(check(raw, context)) == {"POSTURE_DIRECTION"}


def test_reduce_with_net_buying(raw_042: dict[str, Any]) -> None:
    context = make_context()
    raw = make_plan(raw_042, context, [(HELD[0], "ADD", 0.05)], intent="reduce")
    assert blocking_ids(check(raw, context)) == {"POSTURE_DIRECTION"}


def test_hold_with_net_flow_above_tolerance(raw_042: dict[str, Any]) -> None:
    context = make_context()
    # BUY 320,000 x 100 = 3.2% of NAV > 2% tolerance; cash ends at 1.8%.
    raw = make_plan(raw_042, context, [(HELD[0], "ADD", 0.07)], cash_range=(0.0, 0.10))
    assert blocking_ids(check(raw, context)) == {"POSTURE_DIRECTION"}


def test_hold_at_exactly_two_percent_passes(raw_042: dict[str, Any]) -> None:
    context = make_context()
    # BUY 200,000 x 100 = exactly 2% of NAV.
    raw = make_plan(raw_042, context, [(HELD[0], "ADD", 0.058)])
    assert check(raw, context).clean


def test_cash_outside_declared_range(raw_042: dict[str, Any]) -> None:
    context = make_context()
    raw = make_plan(raw_042, context, cash_range=(0.06, 0.10))  # cash stays at 5%
    report = check(raw, context)
    assert blocking_ids(report) == {"CASH_TARGET"}
    assert "5.00%" in report.by_rule("CASH_TARGET")[0].message


FUNDED = [(HELD[0], "TRIM", 0.03), (NEW, "BUY", 0.008)]  # sell 8M to buy 8M


def test_funding_for_without_a_gap(raw_042: dict[str, Any]) -> None:
    context = make_context()
    # Without the sell, cash is 4.2%, still above the 3% floor: the funding claim is false.
    raw = make_plan(raw_042, context, FUNDED, funding_for={"D1": ["D2"]})
    assert blocking_ids(check(raw, context)) == {"FUNDING_GAP"}


def test_funding_for_with_a_real_gap(raw_042: dict[str, Any]) -> None:
    context = make_context()
    # Without the sell, cash is 4.2%, below the 4.5% floor: the funding claim holds.
    raw = make_plan(raw_042, context, FUNDED, cash_range=(0.045, 0.10), funding_for={"D1": ["D2"]})
    assert check(raw, context).clean


# --- CASH_LIMIT / HOLDING_COUNT / WEIGHT_LIMIT -------------------------------------------------


def test_negative_cash(raw_042: dict[str, Any]) -> None:
    context = make_context(cash=5_000_000)
    raw = make_plan(raw_042, context, [(HELD[0], "ADD", 0.05)], cash_range=(0.0, 0.10))
    report = check(raw, context)
    assert blocking_ids(report) == {"CASH_LIMIT", "CASH_TARGET"}
    assert "-0.70%" in report.by_rule("CASH_LIMIT")[0].message


def test_cash_above_25_percent(raw_042: dict[str, Any]) -> None:
    context = make_context(cash=300_000_000)
    raw = make_plan(raw_042, context, cash_range=(0.03, 0.25))
    assert blocking_ids(check(raw, context)) == {"CASH_LIMIT", "CASH_TARGET"}


def test_too_few_holdings(raw_042: dict[str, Any]) -> None:
    context = make_context(holdings={t: 380_000 for t in HELD[:19]})
    report = check(make_plan(raw_042, context), context)
    assert blocking_ids(report) == {"HOLDING_COUNT"}
    assert "19 holdings" in report.by_rule("HOLDING_COUNT")[0].message


def test_overweight_by_buying(raw_042: dict[str, Any]) -> None:
    context = make_context(cash=200_000_000)
    raw = make_plan(
        raw_042, context, [(HELD[0], "ADD", 0.12)], intent="increase", cash_range=(0.0, 0.25)
    )
    assert blocking_ids(check(raw, context)) == {"WEIGHT_LIMIT"}


def test_tsmc_cap_is_25_percent(raw_042: dict[str, Any]) -> None:
    held = {**{t: 380_000 for t in HELD[:24]}, "2330": 240_000}  # 2330: 24% at 1000 NTD
    context = make_context(holdings=held, prev_close={**{t: PRICE for t in HELD}, "2330": 1000.0})
    assert check(make_plan(raw_042, context), context).clean


def test_overweight_by_drift_is_info_only(raw_042: dict[str, Any]) -> None:
    holdings = {t: 380_000 for t in HELD} | {HELD[0]: 1_100_000}  # 11%, nothing bought
    context = make_context(holdings=holdings)
    report = check(make_plan(raw_042, context, cash_range=(0.0, 0.10)), context)
    assert report.clean
    assert "5 trading days" in report.by_rule("WEIGHT_LIMIT")[0].message


# --- Context problems --------------------------------------------------------------------------


def test_missing_price_raises(raw_042: dict[str, Any]) -> None:
    context = make_context()
    raw = make_plan(raw_042, context)
    broken = make_context(prev_close={t: PRICE for t in HELD[1:]})
    with pytest.raises(MissingPriceError) as excinfo:
        check(raw, broken)
    assert excinfo.value.tickers == [HELD[0]]


def test_no_context_skips_portfolio_rules() -> None:
    report = validate_file(TEAM_043)
    assert not report.by_rule("ORDER_FORMULA")
