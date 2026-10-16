"""Dry run of the whole pipeline on real market data, then edge cases that must stop a run.

    python scripts/dry_run.py                          # day 1 = 2026-10-15, day 2 = next day
    python scripts/dry_run.py --day1 2026-10-14

Day 1 starts from all cash. Day 2 starts from a DataPack made by settling day 1's orders at the
real average prices, as the organizer would. Both days call the model in config/settings.yaml.

The sources and observations are generated from exchange quotes: a stand-in for the teammate's
SourceModule and our ObservationModule. Everything is written to runs/dryrun/.
"""

import argparse
import json
import shutil
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from statistics import mean

from dplan.context import ContextError
from dplan.core.simulate import BUY_FEE_RATE, SELL_FEE_RATE, SELL_TAX_RATE
from dplan.datapack import DataPackError
from dplan.fallback import FallbackError, build_fallback_plan
from dplan.llm import LLMError, make_client
from dplan.llm.fake import FakeLLMClient
from dplan.market_data import (
    DailyQuotes,
    get_daily_quotes,
    is_trading_day,
    previous_trading_day,
)
from dplan.models import (
    Observation,
    load_dplan,
    load_portfolio_context,
    load_universe,
    write_dplan,
)
from dplan.paths import RUNS_DIR
from dplan.pipeline import ObservationStage, PipelineError, run_pipeline
from dplan.settings import load_settings
from dplan.validator import validate_file

sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]

RUNS = RUNS_DIR / "dryrun"
universe = load_universe()
settings = load_settings()


# --- Inputs a real day would get from the teammate and the backend -----------------------------


def next_trading_day(day: date) -> date:
    day += timedelta(days=1)
    while not is_trading_day(day):
        day += timedelta(days=1)
    return day


def last_trading_days(day: date, n: int) -> list[date]:
    """The n trading days before `day`, newest first."""
    days = [previous_trading_day(day)]
    while len(days) < n:
        days.append(previous_trading_day(days[-1]))
    return days


def write_sources_and_observations(trade_date: date) -> None:
    """sources.json (the two exchanges) and observations.json (market breadth + one per
    AI-chain stock: close, 1-day and 5-day change, trading value against its 5-day average)."""
    days = last_trading_days(trade_date, 6)  # T-1 and the 5 trading days before it
    quotes = [get_daily_quotes(d, universe, allow_unlisted=True) for d in days]
    today, yesterday, five_ago = quotes[0], quotes[1], quotes[5]

    def pct_change(ticker: str, before: DailyQuotes) -> float:
        return round((today.quotes[ticker].close / before.quotes[ticker].close - 1) * 100, 2)

    as_of = f"{days[0]}T14:30:00+08:00"
    sources = [
        {"source_id": "S1", "authority": "twse", "url": today.urls[0], "content_as_of": as_of},
        {"source_id": "S2", "authority": "tpex", "url": today.urls[1], "content_as_of": as_of},
    ]

    traded = [t for t in universe.tickers if all(t in q.quotes for q in quotes)]
    changes = [pct_change(t, yesterday) for t in traded]
    up = sum(1 for c in changes if c > 0)
    observations = [
        Observation(
            obs_id="O1",
            source_ref=["S1", "S2"],
            topic="tw_market",
            statement=f"{days[0]} 股票池 {len(traded)} 檔中 {up} 檔上漲，"
            f"平均漲跌 {mean(changes):+.2f}%",
            values={"up_count": up, "avg_chg_pct": round(mean(changes), 2)},
        )
    ]
    for stock in universe.stocks:
        ticker = stock.ticker
        if stock.ai_chain is None or ticker not in traded:
            continue
        close = today.quotes[ticker].close
        one_day, five_day = pct_change(ticker, yesterday), pct_change(ticker, five_ago)
        ratio = round(
            today.quotes[ticker].value / mean(q.quotes[ticker].value for q in quotes[1:]), 2
        )
        observations.append(
            Observation(
                obs_id=f"O{len(observations) + 1}",
                source_ref=["S1" if stock.market == "twse" else "S2"],
                topic="stock_quote",
                statement=f"{stock.name}（{ticker}，{stock.ai_chain}）收 {close:g} 元，"
                f"日漲跌 {one_day:+.2f}%，5 日漲跌 {five_day:+.2f}%，"
                f"成交金額為前 5 日平均的 {ratio:g} 倍",
                values={"close": close, "chg_1d_pct": one_day, "chg_5d_pct": five_day,
                        "value_ratio_5d": ratio},
            )
        )  # fmt: skip

    day_dir = RUNS / trade_date.isoformat()
    day_dir.mkdir(parents=True, exist_ok=True)
    (day_dir / "sources.json").write_text(json.dumps(sources, indent=2), encoding="utf-8")
    stage = ObservationStage(observations=observations)
    (day_dir / "observations.json").write_text(stage.model_dump_json(indent=2), encoding="utf-8")
    print(f"  inputs: {len(sources)} sources, {len(observations)} observations")


def settle_into_datapack(day1: date, day2: date) -> Path:
    """Fill day 1's orders at day 1's average prices, as the organizer does, and write the
    DataPack the backend would offer for day 2."""
    context = load_portfolio_context(RUNS / day1.isoformat() / "portfolio_context.json")
    plan = load_dplan(next((RUNS / day1.isoformat()).glob("D-Plan_*.json")))
    fills = get_daily_quotes(day1, universe, allow_unlisted=True)

    cash, holdings, excluded = float(context.cash), dict(context.holdings), []
    for order in plan.orders:
        quote = fills.quotes.get(order.ticker)
        if quote is None:  # no trades that day: the order does not fill
            excluded.append(order.ticker)
            continue
        amount = order.shares * quote.avg_price
        if order.side == "BUY":
            cash -= amount * (1 + BUY_FEE_RATE)
            holdings[order.ticker] = holdings.get(order.ticker, 0) + order.shares
        else:
            cash += amount * (1 - SELL_FEE_RATE - SELL_TAX_RATE)
            holdings[order.ticker] -= order.shares

    held = {t: s for t, s in holdings.items() if s > 0}
    closes = fills.closes()
    nav = round(cash + sum(s * closes[t] for t, s in held.items()), 2)
    pack = {
        "schema_version": "3.0", "doc_type": "DataPack", "team_id": settings.team_id,
        "trade_date": day2.isoformat(), "as_of_date": day1.isoformat(),
        "generated_at": f"{day1}T19:00:00+08:00", "missing": [],
        "prev_day_orders": {"outcome": "executed", "void_reasons": [], "excluded_codes": excluded},
        "account": {"cash": round(cash, 2), "cash_ratio_tradable": round(cash / nav, 6),
                    "nav_tradable": nav, "aum": nav, "receivable_cash": 0.0,
                    "holdings_count": len(held)},
        "holdings": [{"code": t, "shares": s, "receivable_shares": 0, "close_price": closes[t],
                      "tradable_weight": round(s * closes[t] / nav, 6)} for t, s in held.items()],
        "compliance": {"violations": 0, "notices": 0, "incidents": []},
    }  # fmt: skip
    path = RUNS / f"datapack_{day2}.json"
    path.write_text(json.dumps(pack, indent=2), encoding="utf-8")
    print(f"  DataPack: NAV {nav:,.0f}, cash {cash / nav:.2%}, {len(held)} holdings")
    return path


# --- The two days ------------------------------------------------------------------------------


def run_day(day: date, datapack: Path | None) -> bool:
    print(f"\n=== {day} " + ("(all cash)" if datapack is None else f"(from {datapack.name})"))
    write_sources_and_observations(day)
    report = run_pipeline(
        day,
        client=make_client(settings.llm),
        team_id=settings.team_id,
        datapack=datapack,
        runs_dir=RUNS,
        log=lambda line: print("  " + line.replace("\n", "\n  ")),
        allow_unlisted=True,  # dry runs of past dates: skip stocks not listed yet, with a warning
    )
    return report.clean


# --- Edge cases --------------------------------------------------------------------------------


def expect_error(label: str, error: type[Exception], action) -> None:  # noqa: ANN001
    try:
        action()
    except error as e:
        print(f"  ok    {label}: {type(e).__name__}: {str(e).splitlines()[0]}")
    else:
        print(f"  FAIL  {label}: expected {error.__name__}, nothing was raised")


def edge_cases(day1: date, day2: date, datapack: Path) -> None:
    print("\n=== edge cases (no model calls)")
    fake = FakeLLMClient([])  # any model call would fail: these cases must stop before one
    pack = json.loads(datapack.read_text(encoding="utf-8"))

    def run_with_pack(changes: dict) -> None:
        path = RUNS / "edge_datapack.json"
        path.write_text(json.dumps(pack | changes), encoding="utf-8")
        run_pipeline(day2, client=fake, team_id=settings.team_id, datapack=path, runs_dir=RUNS,
                     log=lambda _: None, allow_unlisted=True)  # fmt: skip

    expect_error(
        "plan for a market holiday (10/26)",
        ContextError,
        lambda: run_pipeline(
            date(2026, 10, 26),
            client=fake,
            team_id=settings.team_id,
            runs_dir=Path(tempfile.mkdtemp()),
            log=lambda _: None,
        ),
    )
    expect_error(
        "DataPack not settled yet",
        DataPackError,
        lambda: run_with_pack(
            {"missing": ["prev_settlement"], "as_of_date": None, "account": None, "holdings": None}
        ),
    )
    expect_error(
        "DataPack for another trade date",
        DataPackError,
        lambda: run_with_pack({"trade_date": day1.isoformat()}),
    )
    expect_error(
        "DataPack of another team", DataPackError, lambda: run_with_pack({"team_id": "TEAM_OTHER"})
    )

    empty = Path(tempfile.mkdtemp()) / day2.isoformat()
    empty.mkdir()
    shutil.copy(RUNS / day2.isoformat() / "portfolio_context.json", empty)
    expect_error("observations.json missing", PipelineError,
                 lambda: run_pipeline(day2, client=fake, team_id=settings.team_id,
                                      from_stage="analysis", runs_dir=empty.parent,
                                      log=lambda _: None))  # fmt: skip

    # Re-assembling needs no model and gives the same orders.
    plan_path = next((RUNS / day2.isoformat()).glob("D-Plan_*.json"))
    before = load_dplan(plan_path).orders
    again = run_pipeline(day2, client=fake, team_id=settings.team_id, from_stage="assemble",
                         runs_dir=RUNS, log=lambda _: None)  # fmt: skip
    same = again.clean and load_dplan(plan_path).orders == before
    print(f"  {'ok  ' if same else 'FAIL'}  re-run from assemble: no model call, same orders")

    # A hand-edited D-Plan is caught by the Validator.
    edited = load_dplan(plan_path)
    if edited.orders:
        edited.orders[0].shares += 1000
        tampered = Path(tempfile.mkdtemp()) / plan_path.name
        write_dplan(edited, tampered)
        context = load_portfolio_context(RUNS / day2.isoformat() / "portfolio_context.json")
        report = validate_file(tampered, context=context, universe=universe)
        caught = sorted({f.rule_id for f in report.blocking()})
        print(f"  {'FAIL' if report.clean else 'ok  '}  hand-edited shares are caught: {caught}")

    # The manual last resort for a day the model cannot finish.
    context = load_portfolio_context(RUNS / day2.isoformat() / "portfolio_context.json")
    sources = json.loads((RUNS / day2.isoformat() / "sources.json").read_text())
    try:
        fallback = build_fallback_plan(context, sources, team_id=settings.team_id,
                                       code_version="git:dryrun")  # fmt: skip
        print(f"  ok    fallback plan: {len(fallback.no_trade_decisions)} holdings kept, no orders")
    except FallbackError as e:
        print(f"  ok    fallback refused: {e}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--day1", type=date.fromisoformat, default=date(2026, 10, 15))
    day1 = parser.parse_args().day1
    day2 = next_trading_day(day1)

    try:
        if not run_day(day1, datapack=None):
            print("day 1 did not pass the Validator: see validation.txt")
            return 1
        datapack = settle_into_datapack(day1, day2)
        if not run_day(day2, datapack):
            print("day 2 did not pass the Validator: see validation.txt")
            return 1
    except LLMError as e:
        print(f"the model could not produce a valid plan: {e}")
        return 1
    edge_cases(day1, day2, datapack)
    print(f"\nall files: {RUNS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
