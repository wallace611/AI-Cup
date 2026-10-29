"""One-command conditional historical Quant system replay and Q0-Q3 ablations.

Offline, no Azure, no ETF. ORIGINAL BUY/HOLD/TRIM/SELL/SWAP decisions, four
independent books and state chains. Trades use future trade-day *raw close* only
for ex-post fills/marking, never for the t-1 decision. Such a close is an
execution proxy, NOT historical organizer VWAP. PIT and corporate actions remain
unverified. Any impossible transaction voids the WHOLE daily batch with a log.
"""

import argparse
import base64
import csv
import html
import json
import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from dplan.context import INITIAL_CASH
from dplan.datapack import DataPack
from dplan.models import PortfolioContext, load_universe
from dplan.quant.basket import TAX_RATE, day_fee
from dplan.quant.buy import compute_buy
from dplan.quant.compliance import check_plan
from dplan.quant.config import (
    load_buy_config,
    load_hold_config,
    load_sell_config,
    load_swap_config,
    load_trim_config,
)
from dplan.quant.data import TejData, load_tej, snapshot_id
from dplan.quant.hold import HOLD, HoldResult, compute_hold
from dplan.quant.pool import ResearchPool, load_pool
from dplan.quant.sell import compute_sell
from dplan.quant.swap import Overrides, compute_swap
from dplan.quant.trim import compute_trim

VARIANTS = {
    "Q0": (False, False),
    "Q1_no_opportunity_swap": (True, False),
    "Q2_no_discretionary_trim": (False, True),
    "Q3_no_both": (True, True),
}
DEFAULT_WARMUP = 200
START_CAPITAL = INITIAL_CASH
LIQUIDITY_FRACTION = 0.05
TEAM_ID = "T07_OFFLINE_RESEARCH"
MIN_STOCKS_FOR_INITIAL_BUILD = 85


@dataclass
class Book:
    name: str
    cash: float = float(START_CAPITAL)
    holdings: dict[str, int] = field(default_factory=dict)
    states: dict[str, Any] = field(
        default_factory=lambda: {"hold": None, "trim": None, "sell": None, "swap": None}
    )
    rows: list[dict[str, Any]] = field(default_factory=list)
    fills: list[dict[str, Any]] = field(default_factory=list)
    attempts: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    halted: str | None = None
    voids: int = 0
    rejected: int = 0
    liquidity_stress_days: int = 0
    startup_retries: int = 0
    costs: float = 0.0
    turnover: float = 0.0


def clean_price(value: Any) -> float | None:
    try:
        v = float(value)
        return v if math.isfinite(v) and v > 0 else None
    except (ValueError, TypeError):
        return None


def nav_at(book: Book, raw: pd.Series) -> float:
    value = book.cash
    for code, shares in book.holdings.items():
        price = clean_price(raw.get(code))
        if price is None:
            raise ValueError(f"cannot mark held stock {code}; no forward-fill allowed")
        value += shares * price
    if not math.isfinite(value) or value <= 0:
        raise ValueError("invalid NAV")
    return value


def build_pack(book: Book, *, as_of: date, trade_date: date, prices: pd.Series) -> DataPack:
    nav = nav_at(book, prices)
    held = []
    for code, shares in sorted(book.holdings.items()):
        p = clean_price(prices.get(code))
        if p is None:
            raise ValueError(f"missing t-1 holding quote {code}")
        held.append({
            "code": code,
            "shares": shares,
            "receivable_shares": 0,
            "close_price": p,
            "tradable_weight": shares * p / nav,
        })
    last = book.rows[-1] if book.rows else None
    last_status = last["fill_status"] if last else "NO_ORDER"
    prior_order_outcome = (
        "executed" if last_status == "FILLED"
        else "voided" if last_status in ("VOID", "PLAN_REJECTED")
        else "none"
    )
    return DataPack.model_validate({
        "schema_version": "T07-conditional-replay",
        "doc_type": "DataPack",
        "team_id": TEAM_ID,
        "trade_date": trade_date.isoformat(),
        "as_of_date": as_of.isoformat() if book.states["swap"] is not None else None,
        "generated_at": f"{trade_date.isoformat()}T00:00:00+08:00",
        "missing": [],
        "prev_day_orders": {
            "outcome": prior_order_outcome,
            "void_reasons": (
                [last.get("void_reason", "")]
                if prior_order_outcome == "voided" and last else []
            ),
            "excluded_codes": [],
        },
        "account": {
            "cash": book.cash,
            "cash_ratio_tradable": book.cash / nav,
            "nav_tradable": nav,
            "aum": nav,
            "receivable_cash": 0,
            "holdings_count": len(held),
        },
        "holdings": held,
        "compliance": {"violations": 0, "notices": 0, "incidents": []},
    })


def suppress_discretionary_trim(hold: HoldResult) -> HoldResult:
    """Disable strategic REVIEW_RISK trim only; keep cap correction and hard-risk exits."""
    shadow = hold.signals.copy()
    if not shadow.empty:
        shadow.loc[shadow["status"] == "REVIEW_RISK", "status"] = HOLD
    return HoldResult(shadow, hold.state, hold.quality)


def execute_batch(
    book: Book,
    plan: pd.DataFrame,
    *,
    when: date,
    closes: pd.Series,
    amounts: pd.Series,
    prior_nav: float,
    prior_closes: pd.Series | None = None,
    prior_amounts: pd.Series | None = None,
    capacity_model: str = "trade_day_strict",
) -> dict[str, Any]:
    """Atomic cash settlement; no invented partial fills or implicit quote forward fill.

    trade_day_strict: require <=5% actual T-day value; reject entire batch otherwise.
    t1_rule_proxy: respect original plan's T-1 5% capacity rule, additionally
        require T-day positive value and order value <=100% of T-day total value.
        Report any order >5% T-day value as unverifiable execution stress.
    Both use T-day raw close *only after* the Quant decision as an optimistic fill.
    """
    if capacity_model not in ("trade_day_strict", "t1_rule_proxy"):
        raise ValueError(f"unsupported capacity model {capacity_model}")
    orders = []
    if not plan.empty:
        for code, row in plan.iterrows():
            delta = int(row["order_shares"])
            if delta:
                if int(row["target_shares"]) - int(row["shares"]) != delta:
                    raise ValueError(f"{code}: inconsistent target and order shares")
                orders.append((str(code), delta, str(row["origin"])))
    if not orders:
        return {"status": "NO_ORDER", "orders": 0, "cost": 0.0, "turnover": 0.0}
    reasons: list[str] = []
    stressed: list[str] = []
    gross_buy = gross_sell = 0.0
    priced = []
    order_audit: list[dict[str, Any]] = []
    for code, delta, origin in orders:
        p = clean_price(closes.get(code))
        tday_value = clean_price(amounts.get(code))
        prev_p = clean_price(prior_closes.get(code)) if prior_closes is not None else None
        prev_value = (
            clean_price(prior_amounts.get(code)) if prior_amounts is not None else None
        )
        t1_notional = abs(delta) * prev_p if prev_p is not None else None
        tday_notional = abs(delta) * p if p is not None else None
        t1_participation = (
            t1_notional / prev_value
            if t1_notional is not None and prev_value is not None else None
        )
        tday_participation = (
            tday_notional / tday_value
            if tday_notional is not None and tday_value is not None else None
        )
        order_audit.append({
            "date": when.isoformat(), "variant": book.name,
            "ticker": code, "origin": origin,
            "side": "BUY" if delta > 0 else "SELL",
            "signed_shares": delta,
            "prior_close": prev_p, "prior_daily_amount": prev_value,
            "trade_close": p, "trade_daily_amount": tday_value,
            "t1_participation": t1_participation,
            "tday_participation": tday_participation,
            "t1_over_5pct": (
                t1_participation > LIQUIDITY_FRACTION + 1e-12
                if t1_participation is not None else None
            ),
            "tday_over_5pct": (
                tday_participation > LIQUIDITY_FRACTION
                if tday_participation is not None else None
            ),
            "tday_over_100pct": (
                tday_participation > 1.0
                if tday_participation is not None else None
            ),
            "capacity_model": capacity_model,
        })
        if p is None:
            reasons.append(f"{code}: no T-day close price")
            continue
        if tday_value is None:
            reasons.append(f"{code}: no T-day trading value")
        trade_value = abs(delta) * p
        if capacity_model == "trade_day_strict":
            if tday_value is not None and trade_value > LIQUIDITY_FRACTION * tday_value:
                reasons.append(f"{code}: >5% T-day trading value")
        else:
            if prev_p is None or prev_value is None:
                reasons.append(f"{code}: no T-1 price/amount for original Quant limit")
            elif abs(delta) * prev_p > LIQUIDITY_FRACTION * prev_value + 1e-6:
                reasons.append(f"{code}: >5% T-1 Quant trading value")
            if tday_value is not None:
                if trade_value > tday_value:
                    reasons.append(f"{code}: >100% T-day value (not executable)")
                elif trade_value > LIQUIDITY_FRACTION * tday_value:
                    stressed.append(code)
        old = book.holdings.get(code, 0)
        if old + delta < 0:
            reasons.append(f"{code}: oversell")
        priced.append((code, delta, origin, p))
        if delta > 0:
            gross_buy += trade_value
        else:
            gross_sell += trade_value
    fee = float(day_fee(Decimal(str(round(gross_buy + gross_sell, 2)))))
    tax = float(TAX_RATE * Decimal(str(round(gross_sell, 2))))
    projected_cash = book.cash + gross_sell - gross_buy - fee - tax
    if projected_cash < -1e-7:
        reasons.append(f"insufficient T-day cash: {projected_cash:,.0f}")
    batch_status = "VOID" if reasons else "FILLED"
    for audit_row in order_audit:
        audit_row["batch_status"] = batch_status
    # Keep only limiting orders in memory; regular filled orders live in fills.csv.
    # Each retained row carries BUY/SELL and the original Quant module origin.
    book.attempts.extend(
        row for row in order_audit
        if row["t1_over_5pct"] or row["tday_over_5pct"]
        or row["tday_over_100pct"]
        or (batch_status == "VOID" and row["tday_participation"] is None)
    )
    if reasons:
        book.voids += 1
        return {
            "status": "VOID",
            "orders": len(orders),
            "cost": 0.0,
            "turnover": 0.0,
            "reason": "; ".join(reasons[:12]),
        }
    before = dict(book.holdings)
    book.cash = projected_cash
    for code, delta, origin, p in priced:
        after = book.holdings.get(code, 0) + delta
        if after:
            book.holdings[code] = after
        else:
            book.holdings.pop(code, None)
        book.fills.append({
            "date": when.isoformat(),
            "variant": book.name,
            "ticker": code,
            "signed_shares": delta,
            "origin": origin,
            "close_proxy": p,
            "notional": abs(delta) * p,
            "shares_before": before.get(code, 0),
            "shares_after": after,
            "Tday_5pct_stress": code in stressed,
        })
    book.costs += fee + tax
    turnover = (gross_sell + gross_buy) / prior_nav
    book.turnover += turnover
    return {
        "status": "FILLED",
        "orders": len(orders),
        "cost": fee + tax,
        "turnover": turnover,
        "liquidity_stress": stressed,
    }

def commit_observation_states(
    book: Book,
    states: dict[str, Any],
    *,
    initial: bool,
    fill_status: str,
) -> None:
    """Initial build MUST retry on a fresh ledger if the entire batch did not fill.

    Subsequent days retain observation-based module state even if an order
    batch is rejected: HOLD/SELL episodes depend on observed market conditions,
    while actual holdings are always read from the settled Book.
    """
    if initial and fill_status != "FILLED":
        book.startup_retries += 1
        return
    book.states = states


def build_one_day(
    book: Book,
    data: TejData,
    pool: ResearchPool,
    universe: Any,
    cfg: dict[str, Any],
    buy_cache: dict[str, Any],
    *,
    as_of: date,
    trade_date: date,
    prev_prices: pd.Series,
    prev_amount: pd.Series,
    today_prices: pd.Series,
    today_amount: pd.Series,
    capacity_model: str = "trade_day_strict",
) -> None:
    if book.halted:
        return
    try:
        nav_before = nav_at(book, prev_prices)
        pack = build_pack(book, as_of=as_of, trade_date=trade_date, prices=prev_prices)
        valid_t1 = {
            str(c): float(p)
            for c, p in prev_prices.items()
            if clean_price(p) is not None and c in universe.tickers
        }
        context = PortfolioContext(
            trade_date=trade_date,
            prev_nav=round(nav_before),
            cash=round(book.cash),
            holdings=dict(book.holdings),
            prev_close=valid_t1,
        )
        flags = VARIANTS[book.name]
        initial = book.states["swap"] is None and not book.holdings
        buy = buy_cache["initial"] if initial else buy_cache["ordinary"]
        kw = {"as_of": as_of, "trade_date": trade_date, "team_id": TEAM_ID}
        hold = compute_hold(
            data, pool, buy.signals, cfg["hold"], pack, book.states["hold"], **kw
        )
        shadow = suppress_discretionary_trim(hold) if flags[1] else hold
        trim = compute_trim(
            shadow, pack, cfg["trim"], book.states["trim"], dates=data.dates, **kw
        )
        sell = compute_sell(
            hold, trim, pack, cfg["sell"], cfg["trim"], book.states["sell"],
            dates=data.dates, **kw,
        )
        swap = compute_swap(
            buy, hold, sell, pack, pool, cfg["swap"], book.states["swap"],
            dates=data.dates, closes=context.prev_close,
            overrides=Overrides(reject_swap=flags[0]), **kw,
        )
        states = {
            "hold": hold.state,
            "trim": trim.state,
            "sell": sell.state,
            "swap": swap.state,
        }
        problem = list(swap.quality.get("problems") or [])
        if not swap.quality.get("plan_ready", False) and not problem:
            problem = ["swap.plan_ready is false"]
        if not problem:
            report = check_plan(
                swap.plan, pack, trade_date=trade_date,
                intent=swap.quality["intent"], universe=universe,
                benchmarks=[],
            )
            problem += [str(f) for f in report.blocking()]
        if problem:
            # Preserve exact offending original Quant rows for later debugging.
            # Never repair a 0% target weight / positive shares discrepancy silently.
            if any("ORDER_FORMULA" in p for p in problem):
                inconsistent = []
                for code, row in swap.plan.iterrows():
                    if float(row["target_weight"]) == 0 and int(row["target_shares"]) != 0:
                        inconsistent.append(
                            f"{code}: action={row['action']} origin={row['origin']}"
                            f" before={row['shares']} target={row['target_shares']}"
                            f" order={row['order_shares']} weight={row['target_weight']}"
                        )
                if inconsistent:
                    problem.append("Quant mismatched rows: " + " | ".join(inconsistent[:8]))
            # Invalid plans cannot be executed, but historical dates keep rolling.
            # The reason and number of failed days are visible and invalidate
            # performance inference if they exceed the prespecified tolerance.
            fill = {
                "status": "PLAN_REJECTED", "orders": 0,
                "cost": 0.0, "turnover": 0.0,
                "reason": "; ".join(problem[:10]),
            }
            book.rejected += 1
            book.warnings.append({
                "date": trade_date.isoformat(), "type": "PLAN_REJECTED",
                "message": fill["reason"],
            })
        else:
            fill = execute_batch(
                book, swap.plan, when=trade_date, closes=today_prices,
                amounts=today_amount, prior_nav=nav_before,
                prior_closes=prev_prices, prior_amounts=prev_amount,
                capacity_model=capacity_model,
            )
            if fill["status"] == "VOID":
                book.warnings.append({
                    "date": trade_date.isoformat(), "type": "BATCH_VOID",
                    "message": fill.get("reason", ""),
                })
            if fill.get("liquidity_stress"):
                book.liquidity_stress_days += 1
                book.warnings.append({
                    "date": trade_date.isoformat(),
                    "type": "OPTIMISTIC_LIQUIDITY",
                    "message": "T-day orders exceed 5% of that day's value: "
                    + ", ".join(fill["liquidity_stress"]),
                })
        commit_observation_states(book, states, initial=initial, fill_status=fill["status"])
        after_nav = nav_at(book, today_prices)
        book.rows.append({
            "variant": book.name,
            "date": trade_date.isoformat(),
            "as_of": as_of.isoformat(),
            "nav": after_nav,
            "cash": book.cash,
            "positions": len(book.holdings),
            "return_vs_t1_nav": after_nav / nav_before - 1,
            "fill_status": fill["status"],
            "orders": fill["orders"],
            "daily_cost": fill["cost"],
            "turnover": fill["turnover"],
            "void_reason": fill.get("reason", ""),
        })
    except Exception as exc:
        # Any individual engine error must be visible as HALT, not crash the
        # full report or be misrepresented as a successful trading session.
        book.halted = f"{trade_date}: {type(exc).__name__}: {exc}"
        book.warnings.append({
            "date": trade_date.isoformat(), "type": "HALT", "message": str(exc)
        })

def equalweight_static_benchmark(
    data: TejData, pool: ResearchPool, trade_indices: list[int]
) -> tuple[list[dict[str, Any]], str | None]:
    """Buy at first trade-close and hold; missing later mark aborts, never forward fills."""
    if not trade_indices:
        return [], "no historical dates"
    raw = data.panel("close_raw")
    amount = data.panel("amount_twd")
    first = trade_indices[0]
    included = [
        c for c in pool.codes
        if clean_price(raw.iloc[first].get(c)) is not None
        and clean_price(amount.iloc[first].get(c)) is not None
    ]
    if len(included) < 20:
        return [], f"fewer than 20 initially tradeable benchmark stocks: {len(included)}"
    weight = START_CAPITAL / len(included)
    units = {c: weight / float(raw.iloc[first][c]) for c in included}
    series = []
    for i in trade_indices:
        row = raw.iloc[i]
        if any(clean_price(row.get(c)) is None for c in included):
            return series, f"missing component raw quote at {data.dates[i].date()}"
        nav = sum(units[c] * float(row[c]) for c in included)
        series.append({
            "variant": "B3_fixed_2026_pool_proxy",
            "date": data.dates[i].date().isoformat(),
            "nav": nav,
            "cash": 0.0,
            "positions": len(included),
            "fill_status": "BUY_HOLD_PROXY",
        })
    return series, None


def score_nav(rows: list[dict[str, Any]], *, full_length: int) -> dict[str, Any]:
    if len(rows) != full_length or full_length < 40:
        return {"status": "INCOMPLETE", "days": len(rows)}
    nav = np.asarray([float(r["nav"]) for r in rows], dtype=float)
    if not bool(np.isfinite(nav).all()) or np.min(nav) <= 0:
        return {"status": "INVALID_NAV", "days": len(rows)}
    returns = np.diff(np.r_[START_CAPITAL, nav]) / np.r_[START_CAPITAL, nav][:-1]
    total = nav[-1] / START_CAPITAL - 1
    years = len(nav) / 252
    ann = (nav[-1] / START_CAPITAL) ** (1 / years) - 1
    sigma = float(np.std(returns, ddof=1))
    sharpe = float(np.mean(returns) / sigma * np.sqrt(252)) if sigma > 0 else None
    peaks = np.maximum.accumulate(np.r_[START_CAPITAL, nav])[1:]
    dd = nav / peaks - 1
    return {
        "status": "EXPLORATORY_PRICE_ONLY",
        "days": len(rows),
        "total_return": float(total),
        "annualized_return": float(ann),
        "volatility_annual": sigma * math.sqrt(252),
        "sharpe_0rf": sharpe,
        "max_drawdown": float(np.min(dd)),
    }


def annual_returns(rows: list[dict[str, Any]]) -> dict[str, float]:
    result = {}
    prior = float(START_CAPITAL)
    for year in sorted({r["date"][:4] for r in rows}):
        last = next(r for r in reversed(rows) if r["date"].startswith(year))
        result[year] = float(last["nav"]) / prior - 1
        prior = float(last["nav"])
    return result


def build_plots(out: Path, curves: dict[str, list[dict[str, Any]]]) -> None:
    from matplotlib.figure import Figure

    for kind, filename in [
        ("nav", "nav_curves.png"),
        ("drawdown", "drawdown.png"),
        ("excess", "vs_benchmark.png"),
    ]:
        figure = Figure(figsize=(12, 5), layout="constrained")
        ax = figure.subplots()
        baseline = curves.get("B3_fixed_2026_pool_proxy", [])
        bmap = {r["date"]: r["nav"] for r in baseline}
        for name, rows in curves.items():
            if not rows:
                continue
            dates = pd.to_datetime([r["date"] for r in rows])
            nav = np.array([r["nav"] for r in rows], dtype=float)
            if kind == "nav":
                values = nav / START_CAPITAL
            elif kind == "drawdown":
                values = nav / np.maximum.accumulate(np.r_[START_CAPITAL, nav])[1:] - 1
            else:
                if name == "B3_fixed_2026_pool_proxy":
                    continue
                common = [(r["date"], r["nav"], bmap[r["date"]]) for r in rows if r["date"] in bmap]
                if not common:
                    continue
                dates = pd.to_datetime([r[0] for r in common])
                values = np.array([r[1] / r[2] - 1 for r in common])
            ax.plot(dates, values, linewidth=1.7, label=name)
        ax.axhline(0 if kind != "nav" else 1, color="gray", linewidth=0.7)
        ax.set_title({
            "nav": "Indexed net asset value (raw close proxy)",
            "drawdown": "Drawdown from peak",
            "excess": "Relative to static equal-weight benchmark (proxy)",
        }[kind])
        ax.legend(loc="best", fontsize=8)
        ax.grid(alpha=0.25)
        figure.savefig(out / filename, dpi=155)
    figure = Figure(figsize=(12, 5), layout="constrained")
    ax = figure.subplots()
    years = sorted({r["date"][:4] for rs in curves.values() for r in rs})
    names = list(curves)
    width = 0.8 / len(names)
    for j, name in enumerate(names):
        a = annual_returns(curves[name])
        ax.bar(
            [i - 0.4 + (j + 0.5) * width for i in range(len(years))],
            [a.get(y, float("nan")) * 100 for y in years],
            width=width, label=name,
        )
    ax.set_xticks(list(range(len(years))), years)
    ax.set_ylabel("Return (%)")
    ax.set_title("Calendar-year price-only returns (first/last partial years)")
    ax.legend(fontsize=8)
    ax.grid(axis="y", alpha=0.2)
    figure.savefig(out / "annual_returns.png", dpi=155)


def export_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    keys = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)


def run(
    out: Path,
    *,
    first: date | None,
    last: date | None,
    max_days: int | None,
    capacity_model: str = "t1_rule_proxy",
) -> dict[str, Any]:
    if out.exists() or out.is_symlink():
        raise ValueError("output exists: do not overwrite evidence")
    # Load exactly once and reuse the original Quant model in every scenario.
    pool = load_pool()
    universe = load_universe()
    data = load_tej(codes=pool.codes)
    cfg = {
        "buy": load_buy_config(),
        "hold": load_hold_config(),
        "trim": load_trim_config(),
        "sell": load_sell_config(),
        "swap": load_swap_config(),
    }
    dates = data.dates
    raw = data.panel("close_raw")
    amounts = data.panel("amount_twd")
    candidate_indices = [
        i for i in range(DEFAULT_WARMUP, len(dates) - 1)
        if (first is None or dates[i + 1].date() >= first)
        and (last is None or dates[i + 1].date() <= last)
    ]
    # Do not retroactively change the pool based on future information.
    # Tradeable t-1 observations only, and fixed BUY group fingerprint.
    first_ready = next(
        (
            i for i in candidate_indices
            if int(
                ((raw.iloc[i] > 0) & (amounts.iloc[i] > 0)).reindex(
                    pool.codes, fill_value=False
                ).sum()
            ) >= MIN_STOCKS_FOR_INITIAL_BUILD
        ),
        None,
    )
    if first_ready is None:
        raise ValueError("no 85-stock active historical start after warmup")
    indices = [i for i in candidate_indices if i >= first_ready]
    if max_days is not None:
        indices = indices[:max_days]
    if len(indices) < 2:
        raise ValueError("fewer than two study dates")
    scenarios = {name: Book(name) for name in VARIANTS}
    price_anomalies: list[dict[str, Any]] = []
    for step, i in enumerate(indices, 1):
        as_of, t = dates[i].date(), dates[i + 1].date()
        prev_prices, today_prices = raw.iloc[i], raw.iloc[i + 1]
        prev_amount, today_amount = amounts.iloc[i], amounts.iloc[i + 1]
        daily_moves = today_prices / prev_prices - 1
        suspect = daily_moves[(daily_moves.abs() > 0.35) & np.isfinite(daily_moves)]
        for ticker, move in suspect.items():
            price_anomalies.append({
                "date": t.isoformat(),
                "ticker": str(ticker),
                "raw_close_change": float(move),
                "reason": "price jump >35%; review corporate action before NAV inference",
            })
        # Same factual BUY score/candidates across all arms; separate initial/regular modes.
        if all(b.halted for b in scenarios.values()):
            break
        needs_initial = any(
            not b.halted and b.states["swap"] is None for b in scenarios.values()
        )
        needs_ordinary = any(
            not b.halted and b.states["swap"] is not None for b in scenarios.values()
        )
        buy_cache = {}
        try:
            if needs_initial:
                buy_cache["initial"] = compute_buy(
                    data, pool, cfg["buy"], as_of=as_of, trade_date=t, mode="INITIAL_BUILD"
                )
            if needs_ordinary:
                buy_cache["ordinary"] = compute_buy(
                    data, pool, cfg["buy"], as_of=as_of, trade_date=t, mode="SIGNAL_BUY"
                )
        except Exception as exc:
            for book in scenarios.values():
                if not book.halted:
                    book.halted = f"{t}: shared BUY {type(exc).__name__}: {exc}"
                    book.warnings.append({
                        "date": t.isoformat(), "type": "HALT",
                        "message": book.halted,
                    })
            break
        for book in scenarios.values():
            build_one_day(
                book, data, pool, universe, cfg, buy_cache,
                as_of=as_of, trade_date=t, prev_prices=prev_prices,
                prev_amount=prev_amount, today_prices=today_prices,
                today_amount=today_amount, capacity_model=capacity_model,
            )
        if step % 20 == 0:
            print(f"[T07] {step}/{len(indices)} decision dates; as_of={as_of}", flush=True)
    out.mkdir(parents=True, exist_ok=False)
    benchmark, benchmark_blocker = equalweight_static_benchmark(
        data, pool, [i + 1 for i in indices]
    )
    curves = {name: book.rows for name, book in scenarios.items()}
    curves["B3_fixed_2026_pool_proxy"] = benchmark
    summaries = {
        name: {
            **score_nav(rows, full_length=len(indices)),
            "annual_returns": annual_returns(rows),
            "terminal_nav": rows[-1]["nav"] if rows else None,
            "halted": scenarios[name].halted if name in scenarios else benchmark_blocker,
            "void_batches": scenarios[name].voids if name in scenarios else None,
            "rejected_plans": scenarios[name].rejected if name in scenarios else None,
            "liquidity_stress_days": (
                scenarios[name].liquidity_stress_days if name in scenarios else None
            ),
            "initial_build_retries": (
                scenarios[name].startup_retries if name in scenarios else None
            ),
            "total_cost": scenarios[name].costs if name in scenarios else 0.0,
            "sum_daily_turnover": scenarios[name].turnover if name in scenarios else None,
            "completed": len(rows) == len(indices),
        }
        for name, rows in curves.items()
    }
    for name, book in scenarios.items():
        item = summaries[name]
        item["executed_fills"] = len(book.fills)
        item["void_fraction"] = book.voids / len(indices)
        item["rejected_fraction"] = book.rejected / len(indices)
        item["liquidity_stress_fraction"] = book.liquidity_stress_days / len(indices)
        if item["completed"] and not book.fills:
            item["status"] = "UNUSABLE_NO_EXECUTION"
            item["completed"] = False
        elif item["completed"] and item["void_fraction"] > 0.05:
            item["status"] = "UNUSABLE_TOO_MANY_BATCH_VOIDS"
            item["completed"] = False
        elif item["completed"] and item["rejected_fraction"] > 0.05:
            item["status"] = "UNUSABLE_TOO_MANY_INVALID_PLANS"
            item["completed"] = False
        elif item["completed"] and item["liquidity_stress_fraction"] > 0.05:
            item["status"] = "UNUSABLE_OPTIMISTIC_TDAY_LIQUIDITY"
            item["completed"] = False
        if not item["completed"]:
            for metric in (
                "total_return", "annualized_return", "volatility_annual",
                "sharpe_0rf", "max_drawdown",
            ):
                item[metric] = None
    original = summaries["Q0"]
    for name, value in summaries.items():
        if name.startswith("Q") and name != "Q0":
            value["paired_terminal_return_delta_pp_vs_Q0"] = (
                100 * (value["total_return"] - original["total_return"])
                if value.get("completed")
                and original.get("completed")
                and value.get("total_return") is not None
                and original.get("total_return") is not None
                else None
            )
    meta = {
        "study": "T07-conditional-original-quant-system-4-arm-v1",
        "run_start": dates[indices[0] + 1].date().isoformat(),
        "run_end": dates[indices[-1] + 1].date().isoformat(),
        "expected_sessions": len(indices),
        "sampled_sessions": len(scenarios["Q0"].rows),
        "warmup_sessions": DEFAULT_WARMUP,
        "original_pool": len(pool.codes),
        "data_fingerprint": snapshot_id(data),
        "configs": {key: val.sha256 for key, val in cfg.items()},
        "ablation": {
            "Q1": "reject only optional opportunity pair; all necessary SWAP allocation remains",
            "Q2": (
                "suppress HOLD REVIEW_RISK signal only for TRIM while keeping "
                "overweight correction and SELL hard-risk/severe-risk logic"
            ),
            "Q3": "both Q1 and Q2",
        },
        "execution": (
            "T-day raw close ex-post; atomic fill; " + capacity_model
        ),
        "capacity_model": capacity_model,
        "t1_proxy_warning": (
            "If enabled, >5% T-day trading value is an OPTIMISTIC_LIQUIDITY "
            "warning rather than a feasible execution guarantee"
        ),
        "baseline": "Buy/hold equal-weight start-day tradable subset of current 106 pool",
        "delisted_filter": (
            "observed positive t-1 price and daily traded amount, "
            "not authenticated listings"
        ),
        "revenue": "latest known published_date per original Quant logic; vintage not verified",
        "price": (
            "cash-stock NAV excludes dividends, splits "
            "and other corporate-action entitlements"
        ),
        "active_share": "UNTESTED, excluded by explicit exploratory protocol",
        "status": "EXPLORATORY_PIT_BLOCKED",
        "raw_price_jump_warnings": len(price_anomalies),
        "capacity_violation_audit": (
            "capacity_violations.csv records only limiting orders with side/origin; "
            "not a complete order book"
        ),
        "reject_and_void_quality_gate": (
            "no execution, >5% days with VOID or PLAN_REJECTED, or >5% "
            "T-day liquidity stress invalidates full-return inference"
        ),
        "not_official_vwap": True,
        "not_oos": True,
        "debug_only": max_days is not None,
        "limitations": [
            "2026 fixed survivor/selection universe across historical dates",
            "restated TEJ adjusted price feature vintage and corporate actions not authenticated",
            "no original time-stamped ETF data; not a competition-compliant trial",
            "close proxy does not establish official VWAP fills or lot availability",
            "scenario halts or batch voids cannot be silently dropped from results",
            "benchmark only represents price-only buy-and-hold of initially observable subset",
            "time split 2025+ is retrospective, not a pre-registered untouched OOS",
        ],
    }
    result = {"metadata": meta, "variants": summaries}
    (out / "report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    export_csv(out / "nav_daily.csv", [r for rows in curves.values() for r in rows])
    export_csv(out / "fills.csv", [r for b in scenarios.values() for r in b.fills])
    export_csv(out / "capacity_violations.csv", [r for b in scenarios.values() for r in b.attempts])
    export_csv(out / "raw_price_anomalies.csv", price_anomalies)
    export_csv(
        out / "issues.csv",
        [{"variant": b.name, **w} for b in scenarios.values() for w in b.warnings],
    )
    build_plots(out, curves)
    lines = [
        "# T07：一鍵 Quant 全系統歷史探索回測",
        "",
        "**非正式 PIT、非官方成交回測；嚴禁將本結果稱為競賽合規或模組因果證明。**",
        "",
        f"涵蓋 {meta['run_start']} 至 {meta['run_end']}；{len(indices)} 個 TEJ 交易日，",
        f"原 Quant 106 池；TEJ 指紋 {meta['data_fingerprint'][:16]}。",
        "",
        "| 組別 | 完成天數 | 期末 NAV (NTD) | 總報酬 | 年化 | "
        "Sharpe (Rf=0) | MDD | VOID | 計畫拒絕 | T日量能警告 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, item in summaries.items():
        def pct(x: Any) -> str:
            return "無法判定" if x is None else f"{100*x:.2f}%"
        sharpe = "無法判定" if item.get("sharpe_0rf") is None else f"{item['sharpe_0rf']:.3f}"
        nav = item["terminal_nav"]
        lines.append(
            f"| {name} | {item['days']}/{len(indices)} | "
            f"{nav:,.0f} | {pct(item.get('total_return'))} | "
            f"{pct(item.get('annualized_return'))} | {sharpe} | "
            f"{pct(item.get('max_drawdown'))} | {item['void_batches']} | "
            f"{item['rejected_plans']} | {item['liquidity_stress_days']} |"
            if nav is not None
            else (
                f"| {name} | 0/{len(indices)} | 無法判定 | 無法判定 | "
                f"無法判定 | 無法判定 | 無法判定 | {item['void_batches']} | "
                f"{item['rejected_plans']} | {item['liquidity_stress_days']} |"
            )
        )
    lines += ["", "## 中止與交易作廢診斷", ""]
    for name, book in scenarios.items():
        counts: Counter[str] = Counter()
        for w in book.warnings:
            if w["type"] != "BATCH_VOID":
                continue
            message = w["message"]
            categories = (
                ("t1_above_5pct", ">5% T-1 Quant trading value"),
                ("tday_above_5pct", ">5% T-day trading value"),
                ("tday_above_100pct", ">100% T-day value"),
                ("no_tday_trading_value", "no T-day trading value"),
                ("no_tday_price", "no T-day close price"),
                ("no_t1_price_amount", "no T-1 price/amount"),
                ("insufficient_tday_cash", "insufficient T-day cash"),
            )
            any_matched = False
            for label, needle in categories:
                if needle in message:
                    counts[label] += 1
                    any_matched = True
            if not any_matched:
                counts["other_whole_batch_void"] += 1
        lines.append(
            f"- **{name}**: HALT = {book.halted or '無'}；"
            f"VOID = {book.voids}；拒絕計畫 = {book.rejected}；"
            f"初始建倉重試 = {book.startup_retries}；"
            f"T日量能壓力日 = {book.liquidity_stress_days}；"
            f"成交筆數 = {len(book.fills)}；VOID 類別計數 = {dict(counts)}"
        )
        violation_origins = Counter(
            (a["side"], a["origin"]) for a in book.attempts
            if a["t1_over_5pct"] and a["batch_status"] == "VOID"
        )
        violation_codes = Counter(
            a["ticker"] for a in book.attempts
            if a["t1_over_5pct"] and a["batch_status"] == "VOID"
        )
        lines.append(
            f"  - T-1 限額超限委託類型（筆數）: {violation_origins.most_common(8)}"
        )
        lines.append(
            f"  - T-1 限額超限股票（筆數）: {violation_codes.most_common(10)}"
        )
        earliest_void = next(
            (w for w in book.warnings if w["type"] == "BATCH_VOID"), None
        )
        if earliest_void is not None:
            lines.append(
                f"  - 首次 VOID ({earliest_void['date']}): "
                f"{earliest_void['message'][:240]}"
            )
    lines += [
        "",
        "## 配對消融（同樣起始資金、同日期、各自重算模組和持倉）",
        "",
    ]
    for name in list(VARIANTS)[1:]:
        v = summaries[name]["paired_terminal_return_delta_pp_vs_Q0"]
        lines.append(
            f"- {name} 相對 Q0 期末累積報酬差："
            + ("不可比較，至少一組未完整結束" if v is None else f"{v:+.3f} 個百分點")
        )
    lines += [
        "",
        "## 年度 Q0 報酬與 Benchmark（含首尾不完整年份）",
        "",
        "| 年份 | Q0 | 靜態等權 B3 價格代理 |",
        "|---|---:|---:|",
    ]
    b3 = summaries["B3_fixed_2026_pool_proxy"]["annual_returns"]
    for year, qvalue in summaries["Q0"]["annual_returns"].items():
        bv = b3.get(year)
        lines.append(
            f"| {year} | {qvalue:+.2%} | {bv:+.2%} |"
            if bv is not None else f"| {year} | {qvalue:+.2%} | 無完整行情 |"
        )
    lines += [
        "",
        "## 資料品質和可解讀性",
        "",
        f"- 整段候選交易日：{len(indices)}；Q0 實際完成：{len(scenarios['Q0'].rows)}。",
        f"- Benchmark 中斷原因：{benchmark_blocker or '無'}。",
        "- 任一分支若 HALT，其區間統計會標 INCOMPLETE；不拿較短序列和 Q0 比。",
        "- VOID 表示整批無法在研究代理價、容量和現金下成交；不是成功執行。",
        "- 沒有成交、整批 VOID／不合法計畫／T 日 5% 流動性壓力"
        "各自超過全期 5% 就標 UNUSABLE，不得宣稱完整績效。",
        f"- 成交容量模型：{capacity_model}。t1_rule_proxy "
        "只檢查原 Quant T-1 5% 限額，T日超過5%的成交僅作警告；"
        "不能視為實際可成交價格。",
        "- 調整價僅用於原 Quant 訊號；NAV 使用 TEJ 未調整收盤價代理。",
        "- 未加股利、配股、分割或減資事件，因此績效可能嚴重偏誤。",
        f"- 未調整價單日超過 35% 跳動的股票／日期：{len(price_anomalies)} 筆；"
        "請檢查 raw_price_anomalies.csv 與公司行動。",
        "- 跨年度是描述性穩健性比較，2025 年之後不是 untouched OOS。",
        "",
        "## 圖表",
        "",
        "![NAV](nav_curves.png)",
        "![Drawdown](drawdown.png)",
        "![Excess](vs_benchmark.png)",
        "![Annual](annual_returns.png)",
        "",
        "## 接下來的正式門檻",
        "",
        "要宣稱競賽級策略成效，仍需要歷史官方交易價格／ETF、真實當期股票池、",
        "公司行動與資料發布時點，並事前固定獨立 OOS 方案。",
    ]
    (out / "report.md").write_text("\n".join(lines) + "\n", "utf-8")
    chart_pieces = []
    for filename in (
        "nav_curves.png", "drawdown.png", "vs_benchmark.png", "annual_returns.png"
    ):
        raw_image = (out / filename).read_bytes()
        encoded = base64.b64encode(raw_image).decode("ascii")
        chart_pieces.append(
            f'<section><h2>{html.escape(filename)}</h2>'
            f'<img src="data:image/png;base64,{encoded}" alt="{filename}"></section>'
        )
    page = (
        '<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>T07 Quant 系統探索回測報告</title>'
        '<style>body{margin:2rem auto;max-width:1100px;padding:0 1rem;'
        'background:#f9fafb;color:#1f2937;font-family:system-ui,sans-serif}'
        'section{background:white;border-radius:14px;padding:1rem;'
        'margin:1.2rem 0;border:1px solid #e5e7eb}'
        'img{width:100%;height:auto}pre{white-space:pre-wrap;word-break:break-word;'
        'font-size:0.88rem;line-height:1.6}'
        '</style></head><body><h1>Quant Q0～Q3 多年探索回測</h1>'
        '<p><strong>此為 TEJ 收盤價代理研究，不是競賽正式 PIT 成績。</strong></p>'
        '<section><pre>' + html.escape("\n".join(lines)) + '</pre></section>'
        + "".join(chart_pieces) + '</body></html>'
    )
    (out / "index.html").write_text(page, encoding="utf-8")
    print(f"Report: {out / 'report.md'}")
    print("Status: EXPLORATORY_PIT_BLOCKED; not a competition-valid backtest")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--start", type=date.fromisoformat, default=None)
    parser.add_argument("--end", type=date.fromisoformat, default=None)
    parser.add_argument("--max-days", type=int, default=None, help="debug only")
    parser.add_argument(
        "--capacity-model", choices=("trade_day_strict", "t1_rule_proxy"),
        default="t1_rule_proxy",
    )
    args = parser.parse_args(argv)
    if args.max_days is not None and args.max_days < 2:
        parser.error("--max-days needs >= 2")
    try:
        result = run(
            args.output, first=args.start, last=args.end,
            max_days=args.max_days, capacity_model=args.capacity_model,
        )
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"System study failed: {exc}\n")
    # Any incomplete path is a failed experiment, not a 'good' backtest.
    if any(not item["completed"] for item in result["variants"].values()):
        return 3
    return 2  # Strict historical PIT is never silently marked PASS.


if __name__ == "__main__":
    raise SystemExit(main())
