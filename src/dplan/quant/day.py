"""The quant stage of the pipeline: one trading day of BUY -> HOLD -> TRIM -> SELL -> SWAP [code].

    run_quant(context, pack, ...)   -> QuantPlan, and runs/<T>/quant/:
        buy_signals.csv, hold_signals.csv, trim_signals.csv, sell_signals.csv,
        combined_sell_plan.csv, swap_plan.csv, swap_pairs.csv     every module's full output
        quality.json                                              every module's quality record
        next_{hold,trim,sell,swap}_state.json                     tomorrow's `previous`
        compliance.txt                                            the plan under the shared rules
        quant_plan.json                                           what the reasoning stage reads

Each module reads its state from the newest earlier day under runs/ (never today's own files,
so a re-run of a day gives the same plan). The first, all-cash day with no earlier state is the
initial build (BUY in INITIAL_BUILD mode); every other day is SIGNAL_BUY.

The review stage (dplan.review) plans the same day again with the LLM's choices: prepare_day
runs BUY, HOLD, TRIM and SELL once, plan_day runs SWAP and the rule check per set of overrides.
The review's no-buy blocks of earlier days apply on every engine (dplan.quant.review).

Prices: held stocks at the DataPack's close, others at the official T-1 quotes in the
PortfolioContext (the prices the D-Plan's order formula uses); TEJ is only used for the factors.
"""

import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
from pydantic import BaseModel, ConfigDict

from dplan.core.active_share import EtfHoldings
from dplan.core.report import ValidationReport
from dplan.datapack import DataPack
from dplan.market_data import previous_trading_day
from dplan.models import PortfolioContext, Universe
from dplan.models.dplan import Action, ExposureIntent
from dplan.quant.buy import BuyError, BuyResult, compute_buy
from dplan.quant.compliance import check_plan
from dplan.quant.config import (
    ModuleConfig,
    QuantConfigError,
    load_buy_config,
    load_hold_config,
    load_sell_config,
    load_swap_config,
    load_trim_config,
)
from dplan.quant.data import (
    ADJUSTED,
    INSTITUTIONAL,
    REVENUE,
    TEJ_DIR,
    UNADJUSTED,
    TejData,
    TejDataError,
    load_tej,
)
from dplan.quant.hold import HoldError, HoldResult, HoldState, compute_hold
from dplan.quant.pool import ResearchPool, load_pool
from dplan.quant.review import (
    Carried,
    carried_review,
    persisted_overrides,
    previous_review_state,
)
from dplan.quant.sell import SellError, SellResult, SellState, compute_sell
from dplan.quant.state import StateError, load_state, save_state
from dplan.quant.swap import (
    Overrides,
    SwapError,
    SwapResult,
    SwapState,
    compute_swap,
    locked_sells,
)
from dplan.quant.trim import TrimError, TrimResult, TrimState, compute_trim

QUANT_DIR = "quant"
PLAN_FILENAME = "quant_plan.json"
STATES = {
    "hold": ("next_hold_state.json", HoldState),
    "trim": ("next_trim_state.json", TrimState),
    "sell": ("next_sell_state.json", SellState),
    "swap": ("next_swap_state.json", SwapState),
}


class QuantError(Exception):
    """The quant stage cannot run: TEJ data missing for the day, or inputs that do not match."""


QUANT_ERRORS = (
    QuantError, TejDataError, QuantConfigError, StateError,
    BuyError, HoldError, TrimError, SellError, SwapError,
)  # fmt: skip


# --- What the reasoning stage needs (runs/<T>/quant/quant_plan.json) ---------------------------


class PlanRow(BaseModel):
    """One stock whose shares change today."""

    model_config = ConfigDict(extra="forbid")

    code: str
    action: Action
    origin: str  # RISK_EXIT, RISK_TRIM, OPPORTUNITY_OUT/IN, ..., COMPLIANCE_FILL, INITIAL_BUILD
    shares: int
    target_shares: int
    target_weight: float


class StockFacts(BaseModel):
    """One stock that is held or traded today: its facts, the model's scores and judgments."""

    model_config = ConfigDict(extra="forbid")

    code: str
    name: str
    group: str
    close: float  # official T-1 close
    facts: dict[str, float]  # finite numbers only, for the observations
    scores: dict[str, float]  # the model's numbers, for the inference logic
    statuses: dict[str, str]  # hold / trim / sell status, sell trigger, trim level, ...
    notes: dict[str, str]  # the modules' reasons, revenue period


class GroupScore(BaseModel):
    name: str
    score: float  # H~
    rs20_pct: float  # 20-day return relative to the pool


class MarketFacts(BaseModel):
    pool_size: int
    above_ma20: int  # pool stocks closing above their 20-day average
    median_ret20_pct: float
    top_groups: list[GroupScore]


class TejSource(BaseModel):
    dataset: str  # 調整股價, 未調整股價, 三大法人買賣超, 月營收盈餘資料
    files: int
    sha256: str  # over the dataset's files, as read


class Opportunity(BaseModel):
    old: str
    new: str
    delta_q: float
    streak: int


class QuantPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trade_date: date
    as_of: date
    mode: str  # INITIAL_BUILD or SIGNAL_BUY
    data_snapshot: str
    tej_files: list[TejSource]
    revenue_published: date | None  # the newest monthly revenue the plan can see
    market: MarketFacts
    holdings: dict[str, int]  # tradable shares at the as_of close
    rows: list[PlanRow]
    stocks: dict[str, StockFacts]
    intent: ExposureIntent
    net_exposure: float  # (buys - sells) / NAV
    cash_after: float
    holdings_after: int
    opportunity: Opportunity | None
    compliance_fill: list[str]
    problems: list[str]  # SWAP's unresolved items
    advisories: list[str]  # reported, never blocking (a group over its cap through drift)
    findings: list[str]  # the shared rules (dplan.quant.compliance), blocking ones
    locked_sells: list[str] = []  # hard-risk exits and cap cuts: no review may delay them
    blocked: dict[str, int] = {}  # the review's no-buy blocks running today: code -> days left
    delays: dict[str, int] = {}  # sells delayed by the review on the previous days in a row
    overrides: dict[str, Any] = {}  # what SWAP applied (dplan.quant.swap.Overrides)
    notes: list[str] = []  # for the human running the pipeline (e.g. earlier states ignored)

    @property
    def ready(self) -> bool:
        return not self.problems and not self.findings


def load_quant_plan(path: Path) -> QuantPlan:
    return QuantPlan.model_validate_json(path.read_text(encoding="utf-8"))


# --- Helpers -----------------------------------------------------------------------------------


def all_cash_pack(context: PortfolioContext, team_id: str) -> DataPack:
    """A DataPack for a dry run without one: the context's book, settled at the T-1 close."""
    nav = context.prev_nav
    holdings = [
        {"code": c, "shares": s, "receivable_shares": 0, "close_price": context.prev_close[c],
         "tradable_weight": s * context.prev_close[c] / nav}
        for c, s in context.holdings.items()
    ]  # fmt: skip
    as_of = previous_trading_day(context.trade_date) if holdings else None
    return DataPack.model_validate({
        "schema_version": "dry-run", "doc_type": "DataPack", "team_id": team_id,
        "trade_date": context.trade_date.isoformat(),
        "as_of_date": as_of.isoformat() if as_of else None,
        "generated_at": f"{context.trade_date}T00:00:00+08:00", "missing": [],
        "prev_day_orders": {"outcome": "none", "void_reasons": [], "excluded_codes": []},
        "account": {"cash": context.cash, "cash_ratio_tradable": context.cash / nav,
                    "nav_tradable": nav, "aum": nav, "receivable_cash": 0,
                    "holdings_count": len(holdings)},
        "holdings": holdings,
        "compliance": {"violations": 0, "notices": 0, "incidents": []},
    })  # fmt: skip


def previous_states(runs_dir: Path, trade_date: date) -> dict[str, Any]:
    """The module states of the newest day before `trade_date` that has them (None: none yet)."""
    days = sorted(
        (p for p in runs_dir.glob(f"*/{QUANT_DIR}/{STATES['swap'][0]}")),
        key=lambda p: p.parent.parent.name,
    )
    earlier = [p for p in days if p.parent.parent.name < trade_date.isoformat()]
    if not earlier:
        return dict.fromkeys(STATES)
    folder = earlier[-1].parent
    return {name: load_state(model, folder / file) for name, (file, model) in STATES.items()}


def _tej_source(data: TejData, dataset: str) -> TejSource:
    files = [f for f in data.files if f.dataset == dataset]
    joined = "\n".join(f"{f.path}|{f.sha256}" for f in files)
    return TejSource(
        dataset=dataset, files=len(files), sha256=hashlib.sha256(joined.encode()).hexdigest()
    )


def _finite(values: dict[str, Any]) -> dict[str, float]:
    out = {}
    for key, value in values.items():
        if value is not None and not pd.isna(value) and math.isfinite(float(value)):
            out[key] = round(float(value), 4)
    return out


def _text(value: Any) -> str:
    return "" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value)


# --- The stage ---------------------------------------------------------------------------------


@dataclass
class Day:
    """One trading day up to SWAP: the inputs and the four modules that do not depend on the
    review's overrides, computed once; SWAP can then be planned again with overrides."""

    context: PortfolioContext
    pack: DataPack
    team_id: str
    as_of: date
    mode: str
    data: TejData
    pool: ResearchPool
    universe: Universe
    benchmarks: Sequence[EtfHoldings]
    buy: BuyResult
    hold: HoldResult
    trim: TrimResult
    sell: SellResult
    swap_cfg: ModuleConfig
    previous_swap: SwapState | None
    carried: Carried  # the review's no-buy blocks and delays still running from earlier days
    notes: list[str]


@dataclass
class Planned:
    swap: SwapResult
    report: ValidationReport
    plan: QuantPlan


def prepare_day(
    context: PortfolioContext,
    pack: DataPack,
    *,
    team_id: str,
    runs_dir: Path,
    universe: Universe,
    benchmarks: Sequence[EtfHoldings],
    tej_dir: Path = TEJ_DIR,
) -> Day:
    """Load the data and the earlier states, and run BUY, HOLD, TRIM and SELL."""
    trade = context.trade_date
    as_of = previous_trading_day(trade)
    data, pool = load_tej(tej_dir), load_pool()
    if pd.Timestamp(as_of) not in data.dates:
        raise QuantError(
            f"the TEJ export ends at {data.dates[-1].date()}; export through {as_of} first"
        )
    buy_cfg, hold_cfg, trim_cfg = load_buy_config(), load_hold_config(), load_trim_config()
    prev = previous_states(runs_dir, trade)
    review_prev = previous_review_state(runs_dir, trade)
    notes = []
    # The first competition day: the DataPack has no settlement date and the book is all cash.
    # States of earlier days under runs_dir can only be dry runs; they must not turn the
    # initial build into an ordinary day.
    if pack.as_of_date is None and not context.holdings:
        found = [s.as_of_date for s in (*prev.values(), review_prev) if s is not None]
        if found:
            notes.append(
                f"first day (no settlement date in the DataPack): ignored the states of "
                f"{max(found)} under {runs_dir} (a dry run?)"
            )
        prev, review_prev = dict.fromkeys(STATES), None
    kw = {"as_of": as_of, "trade_date": trade, "team_id": team_id}

    mode = "INITIAL_BUILD" if not context.holdings and prev["swap"] is None else "SIGNAL_BUY"
    buy = compute_buy(data, pool, buy_cfg, as_of=as_of, trade_date=trade, mode=mode)
    hold = compute_hold(data, pool, buy.signals, hold_cfg, pack, prev["hold"], **kw)
    trim = compute_trim(hold, pack, trim_cfg, prev["trim"], dates=data.dates, **kw)
    sell = compute_sell(
        hold, trim, pack, load_sell_config(), trim_cfg, prev["sell"], dates=data.dates, **kw
    )
    carried = carried_review(review_prev, as_of=as_of, team_id=team_id, dates=data.dates)
    return Day(
        context, pack, team_id, as_of, mode, data, pool, universe, benchmarks,
        buy, hold, trim, sell, load_swap_config(), prev["swap"], carried, notes,
    )  # fmt: skip


def plan_day(day: Day, overrides: Overrides | None = None) -> Planned:
    """SWAP with the carried blocks (plus `overrides`, the review's choices), and the rule check."""
    o = overrides or persisted_overrides(day.carried)
    swap = compute_swap(
        day.buy, day.hold, day.sell, day.pack, day.pool, day.swap_cfg, day.previous_swap,
        as_of=day.as_of, trade_date=day.context.trade_date, team_id=day.team_id,
        dates=day.data.dates, closes=day.context.prev_close, overrides=o,
    )  # fmt: skip
    if swap.quality.get("initial_build"):
        raise QuantError("no holdings and no earlier state, but BUY did not run INITIAL_BUILD")
    report = check_plan(
        swap.plan, day.pack, trade_date=day.context.trade_date, intent=swap.quality["intent"],
        universe=day.universe, benchmarks=day.benchmarks,
    )  # fmt: skip
    return Planned(swap, report, _plan(day, swap, report))


def write_day(day: Day, planned: Planned, out: Path) -> None:
    """Every module's output, the plan, and tomorrow's states, into `out`."""
    out.mkdir(parents=True, exist_ok=True)
    buy, hold, trim, sell, swap = day.buy, day.hold, day.trim, day.sell, planned.swap
    tables = {
        "buy_signals": buy.signals, "hold_signals": hold.signals, "trim_signals": trim.signals,
        "sell_signals": sell.signals, "combined_sell_plan": sell.plan,
        "swap_plan": swap.plan, "swap_pairs": swap.pairs,
    }  # fmt: skip
    for name, frame in tables.items():
        frame.to_csv(out / f"{name}.csv", index_label="code", encoding="utf-8-sig")
    qualities = {
        "buy": buy.quality, "hold": hold.quality, "trim": trim.quality,
        "sell": sell.quality, "swap": swap.quality,
    }  # fmt: skip
    (out / "quality.json").write_text(
        json.dumps(qualities, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    for name, result in (("hold", hold), ("trim", trim), ("sell", sell), ("swap", swap)):
        save_state(result.state, out / STATES[name][0])
    (out / "compliance.txt").write_text(planned.report.summary() + "\n", encoding="utf-8")
    (out / PLAN_FILENAME).write_text(planned.plan.model_dump_json(indent=2), encoding="utf-8")


def run_quant(
    context: PortfolioContext,
    pack: DataPack,
    *,
    team_id: str,
    runs_dir: Path,
    universe: Universe,
    benchmarks: Sequence[EtfHoldings],
    tej_dir: Path = TEJ_DIR,
) -> QuantPlan:
    """The quant stage: the five modules for context.trade_date (with the review's blocks still
    running from earlier days), written to runs/<T>/quant/; returns the plan."""
    day = prepare_day(
        context, pack, team_id=team_id, runs_dir=runs_dir, universe=universe,
        benchmarks=benchmarks, tej_dir=tej_dir,
    )  # fmt: skip
    planned = plan_day(day)
    write_day(day, planned, runs_dir / context.trade_date.isoformat() / QUANT_DIR)
    return planned.plan


def _plan(day: Day, swap: SwapResult, report: ValidationReport) -> QuantPlan:
    context, pack, data, pool, as_of = day.context, day.pack, day.data, day.pool, day.as_of
    buy, hold, trim, sell = day.buy, day.hold, day.trim, day.sell
    bs = buy.signals
    holdings = {h.code: h.shares for h in pack.holdings or [] if h.shares > 0}
    rows = [
        PlanRow(
            code=code, action=r["action"], origin=r["origin"], shares=int(r["shares"]),
            target_shares=int(r["target_shares"]), target_weight=float(r["target_weight"]),
        )
        for code, r in swap.plan.iterrows()
    ]  # fmt: skip

    # Market facts (pool breadth and the leading groups).
    close = data.panel("close_adj", until=as_of)[[c for c in pool.codes if c in data.codes]]
    ret20 = (close.iloc[-1] / close.iloc[-21] - 1).dropna()
    above = (bs["close_adj"] > bs["ma20"]).where(bs[["close_adj", "ma20"]].notna().all(axis=1))
    groups = bs.groupby("group_id")[["H_tilde", "rs20"]].first().dropna()
    top = groups.sort_values("H_tilde", ascending=False).head(3)
    market = MarketFacts(
        pool_size=int(above.notna().sum()),
        above_ma20=int(above.fillna(False).astype(bool).sum()),
        median_ret20_pct=round(float(ret20.median() * 100), 2),
        top_groups=[
            GroupScore(name=pool.group_names[int(g)], score=round(float(r["H_tilde"]), 3),
                       rs20_pct=round(float(math.expm1(r["rs20"]) * 100), 2))
            for g, r in top.iterrows()
        ],
    )  # fmt: skip

    # One record per stock held or traded.
    hs = hold.signals
    ts, ss = trim.signals, sell.signals
    q = bs["S"].where(bs["eligible"]).rank(pct=True)
    stocks = {}
    for code in sorted({*holdings, *(r.code for r in rows)}):
        b = bs.loc[code] if code in bs.index else pd.Series(dtype=object)
        h = hs.loc[code] if code in hs.index else pd.Series(dtype=object)
        t = ts.loc[code] if not ts.empty and code in ts.index else pd.Series(dtype=object)
        s = ss.loc[code] if not ss.empty and code in ss.index else pd.Series(dtype=object)
        dist = (b.get("close_adj") - b.get("ma20")) / b.get("atr20") if len(b) else None
        weight = holdings.get(code, 0) * context.prev_close.get(code, 0) / context.prev_nav
        stocks[code] = StockFacts(
            code=code,
            name=pool.names.get(code, code),
            group=pool.group_names.get(pool.group_of.get(code, -1), ""),
            close=float(context.prev_close[code]),
            facts=_finite(
                {
                    "ret20_pct": ret20.get(code, float("nan")) * 100,
                    "ma_distance_atr": dist,
                    "pullback_atr": h.get("pullback_atr"),
                    "foreign_5d_pct": b.get("flow_foreign", float("nan")) * 100,
                    "trust_5d_pct": b.get("flow_trust", float("nan")) * 100,
                    "revenue_yoy_pct": b.get("yoy1", float("nan")) * 100,
                    "revenue_yoy3_pct": b.get("yoy3", float("nan")) * 100,
                    "weight_pct": weight * 100 if weight else None,
                }
            ),  # fmt: skip
            scores=_finite(
                {
                    "S": b.get("S"),
                    "S_pct_rank": q.get(code),
                    "rank": b.get("score_rank"),
                    "H_tilde": b.get("H_tilde"),
                    "rm20": b.get("rm20"),
                    "breakout_atr": b.get("breakout"),
                    "K": h.get("hold_score"),
                    "D": t.get("severity"),
                    "trim_level": t.get("cumulative_level"),
                    "grace_day": h.get("episode_age"),
                    "severe_streak": s.get("severe_streak"),
                    "post_trim_streak": s.get("post_trim_streak"),
                    "weight_cap": h.get("weight_cap"),
                }
            ),  # fmt: skip
            statuses={
                k: v
                for k, v in {
                    "hold": _text(h.get("status")),
                    "trim": _text(t.get("status")),
                    "sell": _text(s.get("status")),
                    "trigger": _text(s.get("trigger_reason")),
                    "buy": _text(b.get("status")),
                }.items()
                if v
            },  # fmt: skip
            notes={
                k: v
                for k, v in {
                    "hold": _text(h.get("reason")),
                    "trim": _text(t.get("reason")),
                    "sell": _text(s.get("reason")),
                    "revenue_period": _text(b.get("revenue_period")),
                }.items()
                if v
            },  # fmt: skip
        )

    published = bs["revenue_published_date"].dropna()
    pairs = swap.pairs
    opportunity = None
    if swap.quality.get("opportunity_pair"):
        r = pairs.set_index("pair").loc[swap.quality["opportunity_pair"]]
        opportunity = Opportunity(
            old=r["old"], new=r["new"], delta_q=float(r["delta_q"]), streak=int(r["streak"])
        )
    return QuantPlan(
        trade_date=context.trade_date,
        as_of=as_of,
        mode=day.mode,
        data_snapshot=buy.quality["data_snapshot"],
        tej_files=[_tej_source(data, n) for n in (ADJUSTED, UNADJUSTED, INSTITUTIONAL, REVENUE)],
        revenue_published=max(published) if len(published) else None,
        market=market,
        holdings=holdings,
        rows=rows,
        stocks=stocks,
        intent=swap.quality["intent"],
        net_exposure=float(swap.quality["net_exposure"]),
        cash_after=float(swap.quality["basket"]["cash_ratio_after"]),
        holdings_after=int(swap.quality["basket"]["holdings_after"]),
        opportunity=opportunity,
        compliance_fill=list(swap.quality.get("compliance_fill", [])),
        problems=list(swap.quality["problems"]),
        advisories=list(swap.quality.get("advisories", [])),
        findings=[str(f) for f in report.blocking()],
        locked_sells=sorted(locked_sells(hold, sell)),
        blocked=day.carried.blocks,
        delays=day.carried.delays,
        overrides=swap.quality.get("overrides", {}),
        notes=day.notes,
    )
