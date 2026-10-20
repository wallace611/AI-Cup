"""Dry run of the whole pipeline on real market data over several days, then a summary.

    python scripts/dry_run.py --day1 2026-09-15 --days 5                  # agent engine
    python scripts/dry_run.py --day1 2026-09-15 --days 5 --engine quant   # no LLM

Day 1 starts from all cash. Each plan's orders are then filled at that trade date's real average
prices with fees and tax, as the organizer does, which gives the DataPack the next day starts
from; the module states pass from day to day through the run's folder, as in the competition.
The last day's plan is settled the same way, so the summary covers every plan made.

Engines (dplan.pipeline): agent (default) = quant models + the LLM review, calling the model in
config/settings.yaml once or more a day; quant = no LLM; llm = the old pure-LLM engine, which
gets sources and observations generated from exchange quotes (a stand-in for the teammates).
agent and quant need the TEJ export through the day before the last trade date.

Each run writes to its own folder, runs/dryrun/<engine>_<day1>/, never to the real runs/.
The model may remember how past dates turned out: an agent dry run checks that the pipeline
works day after day, it does not measure the LLM's skill.
"""

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from statistics import mean

from dplan.core.simulate import BUY_FEE_RATE, SELL_FEE_RATE, SELL_TAX_RATE
from dplan.llm import LLMError, make_client
from dplan.market_data import (
    DailyQuotes,
    MarketDataError,
    get_daily_quotes,
    is_trading_day,
    previous_trading_day,
)
from dplan.models import DPlan, Observation, load_dplan, load_portfolio_context, load_universe
from dplan.paths import RUNS_DIR
from dplan.pipeline import ObservationStage, PipelineError, run_pipeline
from dplan.quant.day import QUANT_ERRORS
from dplan.settings import load_settings

sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]

RUNS = RUNS_DIR / "dryrun"  # main() points it at the run's own folder
INITIAL_NAV = 1_000_000_000
universe = load_universe()
settings = load_settings()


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


def quotes_of(day: date) -> DailyQuotes:
    # Dry runs of past dates: skip stocks not listed yet under their code, with a warning.
    return get_daily_quotes(day, universe, allow_unlisted=True)


# --- Inputs a real day would get from the teammate and the backend -----------------------------


def write_sources_and_observations(trade_date: date) -> None:
    """sources.json (the two exchanges) and observations.json (market breadth + one per
    AI-chain stock: close, 1-day and 5-day change, trading value against its 5-day average)."""
    days = last_trading_days(trade_date, 6)  # T-1 and the 5 trading days before it
    quotes = [quotes_of(d) for d in days]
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


# --- Settlement: what the organizer does after the close --------------------------------------


@dataclass
class Settled:
    """The portfolio after a trade date's orders filled, valued at that day's close."""

    day: date
    cash: float
    holdings: dict[str, int]
    closes: dict[str, float]
    excluded: list[str]  # orders that did not fill (no trades that day)

    @property
    def nav(self) -> float:
        return self.cash + sum(s * self.closes[t] for t, s in self.holdings.items())


def settle(day: date) -> Settled:
    """Fill `day`'s orders at `day`'s average prices, with fees and tax."""
    context = load_portfolio_context(RUNS / day.isoformat() / "portfolio_context.json")
    fills = quotes_of(day)
    cash, holdings, excluded = float(context.cash), dict(context.holdings), []
    for order in plan_of(day).orders:
        quote = fills.quotes.get(order.ticker)
        if quote is None:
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
    return Settled(day, cash, held, fills.closes(), excluded)


def write_datapack(settled: Settled, next_day: date) -> Path:
    """The DataPack the backend would offer for `next_day`."""
    nav, cash = round(settled.nav, 2), round(settled.cash, 2)
    closes = settled.closes
    pack = {
        "schema_version": "3.0", "doc_type": "DataPack", "team_id": settings.team_id,
        "trade_date": next_day.isoformat(), "as_of_date": settled.day.isoformat(),
        "generated_at": f"{settled.day}T19:00:00+08:00", "missing": [],
        "prev_day_orders": {"outcome": "executed", "void_reasons": [],
                            "excluded_codes": settled.excluded},
        "account": {"cash": cash, "cash_ratio_tradable": round(cash / nav, 6),
                    "nav_tradable": nav, "aum": nav, "receivable_cash": 0.0,
                    "holdings_count": len(settled.holdings)},
        "holdings": [{"code": t, "shares": s, "receivable_shares": 0, "close_price": closes[t],
                      "tradable_weight": round(s * closes[t] / nav, 6)}
                     for t, s in settled.holdings.items()],
        "compliance": {"violations": 0, "notices": 0, "incidents": []},
    }  # fmt: skip
    path = RUNS / f"datapack_{next_day}.json"
    path.write_text(json.dumps(pack, indent=2), encoding="utf-8")
    return path


# --- Running and summarising -------------------------------------------------------------------


def plan_of(day: date) -> DPlan:
    return load_dplan(next((RUNS / day.isoformat()).glob("D-Plan_*.json")))


def run_day(day: date, datapack: Path | None, engine: str) -> bool:
    print(f"\n=== {day} " + ("(all cash)" if datapack is None else f"(from {datapack.name})"))
    if engine == "llm":
        write_sources_and_observations(day)
    report = run_pipeline(
        day,
        engine=engine,
        client=make_client(settings.llm) if engine != "quant" else None,
        team_id=settings.team_id,
        datapack=datapack,
        runs_dir=RUNS,
        log=lambda line: print("  " + line.replace("\n", "\n  ")),
        allow_unlisted=True,
    )
    return report.clean


def universe_return(first: date, last: date) -> float:
    """Equal-weighted return of the 150 stocks from the close before `first` to `last`: a rough
    yardstick for what the market did over the same days."""
    start, end = quotes_of(previous_trading_day(first)).closes(), quotes_of(last).closes()
    both = start.keys() & end.keys()
    return mean(end[t] / start[t] - 1 for t in both)


def review_changes(day: date) -> dict[str, str]:
    """What the LLM review changed on `day` (agent engine): {ticker: choice}."""
    path = RUNS / day.isoformat() / "review.json"
    if not path.is_file():
        return {}
    choices = json.loads(path.read_text(encoding="utf-8"))["choices"]
    return {c: x for c, x in choices.items() if x not in ("follow", "keep")}


def summarize(results: list[Settled]) -> None:
    print("\n=== summary (orders filled at each trade date's average price, valued at its close)")
    print(f"{'date':<11}{'view':<28}{'orders':>7}{'NAV':>17}{'day':>9}{'cash':>8}{'held':>6}")
    previous = INITIAL_NAV
    tokens_in = tokens_out = 0
    for settled in results:
        plan = plan_of(settled.day)
        view = plan.market_view
        stance = f"{view.regime}/{view.posture.net_exposure_intent}"
        nav, cash_pct, held = settled.nav, settled.cash / settled.nav, len(settled.holdings)
        print(f"{settled.day!s:<11}{stance:<28}{len(plan.orders):>7}{nav:>17,.0f}"
              f"{nav / previous - 1:>+9.2%}{cash_pct:>8.2%}{held:>6}")  # fmt: skip
        if settled.excluded:
            print(f"{'':<11}did not fill (no trades): {settled.excluded}")
        changed = review_changes(settled.day)
        if changed:
            print(f"{'':<11}review changed: {changed}")
        previous = nav
        tokens_in += plan.agent_metadata.input_tokens or 0
        tokens_out += plan.agent_metadata.output_tokens or 0

    total = results[-1].nav / INITIAL_NAV - 1
    yardstick = universe_return(results[0].day, results[-1].day)
    print(f"\ntotal return {total:+.2%} | 150 stocks equal-weighted {yardstick:+.2%} "
          f"| difference {total - yardstick:+.2%}")  # fmt: skip
    print(f"tokens: {tokens_in:,} in / {tokens_out:,} out over {len(results)} day(s)")


def main() -> int:
    global RUNS
    parser = argparse.ArgumentParser()
    parser.add_argument("--day1", type=date.fromisoformat, default=date(2026, 9, 15))
    parser.add_argument("--days", type=int, default=2, help="number of trading days to run")
    parser.add_argument("--engine", default="agent", choices=["agent", "quant", "llm"])
    args = parser.parse_args()
    RUNS = RUNS_DIR / "dryrun" / f"{args.engine}_{args.day1}"

    days = [args.day1]
    while len(days) < args.days:
        days.append(next_trading_day(days[-1]))

    results: list[Settled] = []
    datapack = None
    for day in days:
        try:
            if not run_day(day, datapack, args.engine):
                print(f"{day} did not pass the Validator: see runs/dryrun/{day}/validation.txt")
                break
            settled = settle(day)
        except LLMError as e:
            print(f"the model could not produce a valid plan: {e}")
            break
        except QUANT_ERRORS + (PipelineError,) as e:  # TEJ not exported far enough, a failed check
            print(f"{day}: {type(e).__name__}: {e}")
            break
        except MarketDataError as e:  # prices not published yet, or downloads kept failing
            print(f"{day}: market data problem: {e}")
            break
        results.append(settled)
        print(f"  settled: NAV {settled.nav:,.0f}, cash {settled.cash / settled.nav:.2%}, "
              f"{len(settled.holdings)} holdings")  # fmt: skip
        datapack = write_datapack(settled, next_trading_day(day))

    if results:
        summarize(results)
    print(f"\nall files: {RUNS}")
    return 0 if len(results) == len(days) else 1


if __name__ == "__main__":
    sys.exit(main())
