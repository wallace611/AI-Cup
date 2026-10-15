"""Fallback no-trade plan: valid on a normal day, refused on day 1."""

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from conftest import HELD, make_context
from dplan.fallback import FallbackError, build_fallback_plan
from dplan.models import dump_dplan

RUN_TIME = datetime(2026, 10, 27, 7, 0, tzinfo=ZoneInfo("Asia/Taipei"))

SOURCE: dict[str, Any] = {
    "source_id": "S12",
    "authority": "twse",
    "url": "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
    "content_as_of": "2026-10-26T18:30:00+08:00",
    "raw_rows": ["internal field, must be stripped"],
}


def test_fallback_plan_is_valid_and_trades_nothing() -> None:
    from dplan.validator import validate

    context = make_context()
    plan = build_fallback_plan(
        context, [SOURCE], team_id="TEAM_042", code_version="git:abc", now=lambda: RUN_TIME
    )
    assert plan.orders == [] and plan.decisions == []
    assert sorted(n.ticker for n in plan.no_trade_decisions) == sorted(HELD)
    assert plan.sources == [
        {k: v for k, v in SOURCE.items() if k != "raw_rows"} | {"source_id": "S1"}
    ]
    report = validate(dump_dplan(plan), filename=plan.filename, context=context)
    assert report.clean, report.summary()


def test_declared_cash_range_contains_current_cash() -> None:
    plan = build_fallback_plan(make_context(), [SOURCE], team_id="T", code_version="git:abc")
    assert plan.market_view.posture.target_cash_pct_range == (0.04, 0.06)  # cash is 5%


def test_day_one_all_cash_is_refused() -> None:
    day_one = make_context(holdings={}, cash=1_000_000_000)
    with pytest.raises(FallbackError, match="holdings"):
        build_fallback_plan(day_one, [SOURCE], team_id="T", code_version="git:abc")


def test_too_much_cash_is_refused() -> None:
    with pytest.raises(FallbackError, match="cash"):
        build_fallback_plan(
            make_context(cash=300_000_000), [SOURCE], team_id="T", code_version="git:abc"
        )


def test_a_source_is_required() -> None:
    with pytest.raises(FallbackError, match="source"):
        build_fallback_plan(make_context(), [], team_id="T", code_version="git:abc")


def test_sources_newer_than_the_run_are_caught_by_the_validator() -> None:
    from dplan.validator import validate

    context = make_context()
    too_early = datetime(2026, 10, 26, 12, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    plan = build_fallback_plan(
        context, [SOURCE], team_id="TEAM_042", code_version="git:abc", now=lambda: too_early
    )
    report = validate(dump_dplan(plan), context=context)
    assert {f.rule_id for f in report.blocking()} == {"TIME_LOOKAHEAD"}
