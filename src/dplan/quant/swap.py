"""SWAP module: necessary replacement, cash allocation and at most one opportunity swap [code].

Spec: docs/spec/SWAP-v1.0-EXCEL106.md. Reads the same day's BUY, HOLD and SELL results (SELL
carries TRIM) and the DataPack; writes one internal plan, never an order.

Order of work (§1):
    1. keep SELL's combined plan (SELL_ALL and the remaining TRIMs) as the base;
    2. the buyable set: BUY candidates, minus stocks sold / trimmed today, exit intents, the
       re-entry cooldown, odd-lot or non-HOLD holdings and stocks without a traded value (§4);
    3. new stocks up to 20 holdings, by buy_preference; then cash down to about 20% by the
       allocation rule argmin v_j / b_j, one lot (or a minimum new position) at a time (§6);
    4. only if that plan passes with nothing unresolved: try one confirmed opportunity pair
       (old -> new, Q gap >= 0.25 for 2 days); keep it only if the whole batch still passes.

Every step checks the stock, liquidity, group, holding-count and cash limits on running totals;
the result is then checked strictly by basket.precheck (Decimal, fee rounded on the day total).
"""

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd
from pydantic import BaseModel, ConfigDict

from dplan.core.limits import INTERNAL_LIMITS, OFFICIAL_LIMITS
from dplan.datapack import DataPack
from dplan.orders import LOT
from dplan.quant.basket import (
    COMMISSION_RATE,
    TAX_RATE,
    BasketCheck,
    encode_weight,
    lots_down,
    precheck,
)
from dplan.quant.buy import BuyResult
from dplan.quant.config import ModuleConfig
from dplan.quant.hold import HOLD, HoldResult
from dplan.quant.pool import ResearchPool
from dplan.quant.rank import q_rank
from dplan.quant.sell import SellResult
from dplan.quant.state import ModuleState, StateError, continuity, pack_sha256

RISK_EXIT = "RISK_EXIT"
RISK_TRIM = "RISK_TRIM"
OPPORTUNITY_OUT = "OPPORTUNITY_OUT"
OPPORTUNITY_IN = "OPPORTUNITY_IN"
ALLOCATION = "REPLACEMENT_OR_CASH_ALLOCATION"
COMPLIANCE_FILL = "COMPLIANCE_FILL"
INITIAL_BUILD = "INITIAL_BUILD"
INITIAL_BUILD_REQUIRED = "INITIAL_BUILD_REQUIRED"
REVIEW_TRIM = "REVIEW_TRIM"  # a healthy holding cut by the review stage
REVIEW_ADD = "REVIEW_ADD"  # a healthy holding raised by the review stage
OPPORTUNITY_STATUSES = {"HOLD", "HOLD_GRACE", "REVIEW_RISK"}
GROUP_CAP_PROBLEM = "REVIEW_RISK: over the group cap"
PLAN_COLUMNS = [
    "action", "origin", "group_id", "price", "shares", "target_shares", "order_shares",
    "target_weight", "plan_ready",
]  # fmt: skip


class SwapError(Exception):
    """The BUY, HOLD and SELL results do not belong to the same day, data or DataPack."""


class SwapPosition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    last_actual_shares: int = 0
    held_observations: int = 0  # consecutive settled days seen with shares > 0
    exit_age: int | None = None  # known days since the shares went to zero; None: never seen


class Overrides(BaseModel):
    """Bounded changes to the plan from the review stage (an LLM's choices, checked in code).

    They are constraints on the allocation, never shares or weights written by the model:
    SWAP allocates again with them, so every limit still holds. Hard-risk exits and cap trims
    cannot be delayed; add and reduce apply to healthy (HOLD) whole-lot holdings only.
    """

    model_config = ConfigDict(extra="forbid")

    exclude: list[str] = []  # not bought or added today (BUY, ADD, compliance fill)
    delay: list[str] = []  # keep today's shares instead of a TRIM or a non-hard-risk SELL_ALL
    preference: dict[str, float] = {}  # multiplier on a candidate's buy_preference
    add: dict[str, float] = {}  # a healthy holding: raise by this weight (fraction of NAV)
    reduce: dict[str, float] = {}  # a healthy holding: cut by this weight, keeping one lot
    reject_swap: bool = False  # no opportunity pair today


class SwapState(ModuleState):
    config_fingerprint: str = ""
    positions: dict[str, SwapPosition] = {}
    pairs: dict[str, int] = {}  # "old>new" -> consecutive days the pair qualified


@dataclass
class SwapResult:
    plan: pd.DataFrame  # swap_plan: one row per stock whose shares change
    pairs: pd.DataFrame  # swap_pairs: today's qualifying opportunity pairs
    state: SwapState
    quality: dict[str, Any] = field(default_factory=dict)


def config_fingerprint(shas: list[str], pool: ResearchPool) -> str:
    """One hash over the five module settings and the 106-stock pool."""
    joined = "\n".join([*shas, json.dumps(pool.group_of, sort_keys=True)])
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


# --- Allocation (§6-7) -------------------------------------------------------------------------


@dataclass(frozen=True)
class Buyable:
    price: float
    group: int | None
    max_value: float  # target value limit of a buy: min(8%, cap - 0.5%) x N
    max_buy_value: float  # liquidity: 5% of the day's traded value
    preference: float  # buy_preference
    min_shares: int  # minimum new position: 1% of N, in whole lots, at least one lot


@dataclass
class Allocation:
    target: dict[str, int]
    steps: int = 0
    problems: list[str] = field(default_factory=list)


def min_new_shares(nav: float, price: float, weight: float) -> int:
    return LOT * max(1, math.ceil(weight * nav / (LOT * price)))


def allocate(
    current: dict[str, int],
    base: dict[str, int],
    buyable: dict[str, Buyable],
    prices: dict[str, float],
    groups: dict[str, int],
    *,
    cash: float,
    nav: float,
    cfg: ModuleConfig,
    min_holdings: int,
    cash_target: float,
    spread_new: bool = True,
    forced: dict[str, int] | None = None,
    wished: dict[str, tuple[Buyable, int]] | None = None,
) -> Allocation:
    """Add buys to `base` (current shares with the day's trades so far), within every limit.

    1. New stocks, best preference first, until `min_holdings` (§6.1).
    2. Cash down to `cash_target`, each step to the stock with the lowest bought / preference
       (§6.2). spread_new=True (the spec, for SIGNAL_BUY candidates): any buyable stock may be
       opened. spread_new=False (compliance fill, day-1 build): only the stocks already held get
       more, and the next stock by preference is opened only when none of them can.

    forced: buys that must fit first (the new stock of an opportunity pair); if one does not,
    the allocation stops with a FORCED_BUY_INFEASIBLE problem.
    wished: buys tried next, as many lots as fit (the review's adds to healthy holdings); they
    are not part of the later steps.
    """
    p = cfg.parameters
    wished = wished or {}
    lookup = {**buyable, **{c: b for c, (b, _) in wished.items()}}
    target = {**current, **base}
    prices = {**prices, **{c: b.price for c, b in lookup.items()}}
    sell = sum((q - target[c]) * prices[c] for c, q in current.items() if target[c] < q)
    buy = sum(
        (q - current.get(c, 0)) * prices[c] for c, q in target.items() if q > current.get(c, 0)
    )
    held = sum(1 for q in target.values() if q > 0)
    group_value: dict[int, float] = {}
    for c, q in target.items():
        if q > 0 and c in groups:
            group_value[groups[c]] = group_value.get(groups[c], 0.0) + q * prices[c]
    bought = dict.fromkeys(lookup, 0.0)
    rate, tax = float(COMMISSION_RATE), float(TAX_RATE)

    def after(b: float) -> tuple[float, float]:
        costs = rate * (b + sell) + tax * sell
        return cash + sell - b - costs, nav - costs

    def try_add(code: str, shares: int) -> bool:
        nonlocal buy, held
        s = lookup[code]
        now = target.get(code, 0)
        if (now + shares) * s.price > s.max_value:
            return False
        if (now + shares - current.get(code, 0)) * s.price > s.max_buy_value:
            return False
        if now == 0 and held + 1 > INTERNAL_LIMITS.max_holdings:
            return False
        value = shares * s.price
        cash_after, nav_after = after(buy + value)
        if cash_after / nav_after < INTERNAL_LIMITS.min_cash_pct:
            return False
        if (
            s.group is not None
            and (group_value.get(s.group, 0.0) + value) / nav_after > p["group_cap"]
        ):
            return False
        target[code] = now + shares
        buy += value
        bought[code] += value
        held += now == 0
        if s.group is not None:
            group_value[s.group] = group_value.get(s.group, 0.0) + value
        return True

    out = Allocation(target)
    for code, shares in (forced or {}).items():
        if not try_add(code, shares):
            out.problems.append(f"FORCED_BUY_INFEASIBLE: {code}")
            return out
    for code, (_, shares) in wished.items():
        while shares >= LOT and not try_add(code, shares):
            shares -= LOT

    # 1. New stocks until min_holdings, best preference first.
    by_preference = sorted(buyable, key=lambda c: (-buyable[c].preference, c))
    for code in by_preference:
        if held >= min_holdings:
            break
        if target.get(code, 0) == 0 and current.get(code, 0) == 0:
            try_add(code, buyable[code].min_shares)

    # 2. Cash down to the target: the stock furthest below its preference share.
    active = set(buyable) if spread_new else {c for c in buyable if target.get(c, 0) > 0}
    waiting = [c for c in by_preference if c not in active]
    while True:
        cash_after, nav_after = after(buy)
        if cash_after / nav_after <= cash_target:
            break
        if not active:
            if spread_new:
                break
            while waiting:  # nothing held can take more: open the next stock
                code = waiting.pop(0)
                if target.get(code, 0) == 0 and try_add(code, buyable[code].min_shares):
                    active.add(code)
                    break
            if not active:
                break
            continue
        if out.steps >= p["max_allocation_steps"]:
            out.problems.append("ALLOCATION_STEP_LIMIT")
            break
        out.steps += 1
        code = min(
            active, key=lambda c: (bought[c] / buyable[c].preference, -buyable[c].preference, c)
        )
        shares = LOT if target.get(code, 0) > 0 else buyable[code].min_shares
        if not try_add(code, shares):
            active.discard(code)
    return out


# --- The module --------------------------------------------------------------------------------


def _check(
    current: dict[str, int],
    target: dict[str, int],
    prices: dict[str, float],
    groups: dict[str, int],
    *,
    cash: float,
    nav: float,
    cfg: ModuleConfig,
) -> BasketCheck:
    """The strict batch check: official caps on N', the internal count and cash limits."""
    codes = {*current, *target}
    return precheck(
        current,
        {c: q for c, q in target.items() if q != current.get(c, 0)},
        prices,
        cash=cash,
        nav=nav,
        caps={c: OFFICIAL_LIMITS.weight_cap(c) for c in codes},
        min_holdings=INTERNAL_LIMITS.min_holdings,
        max_holdings=INTERNAL_LIMITS.max_holdings,
        cash_max=INTERNAL_LIMITS.max_cash_pct,
        cash_min=INTERNAL_LIMITS.min_cash_pct,
        groups=groups,
        group_cap=cfg.p("group_cap"),
    )


def _buyable(
    row: pd.Series,
    price: float,
    preference: float,
    group: int | None,
    nav: float,
    cfg: ModuleConfig,
) -> Buyable:
    p = cfg.parameters
    cap = min(p["max_buy_target_weight"], INTERNAL_LIMITS.weight_cap(str(row.name)))
    return Buyable(
        price=price,
        group=group,
        max_value=cap * nav,
        max_buy_value=p["max_amount_participation"] * float(row["amount_twd_asof"]),
        preference=preference,
        min_shares=min_new_shares(nav, price, p["min_new_position_weight"]),
    )


def _verify_inputs(
    buy: BuyResult,
    hold: HoldResult,
    sell: SellResult,
    pack: DataPack,
    *,
    as_of: date,
    trade_date: date,
) -> None:
    for name, quality in (("BUY", buy.quality), ("HOLD", hold.quality), ("SELL", sell.quality)):
        days = (quality.get("as_of"), quality.get("trade_date"))
        if days != (as_of.isoformat(), trade_date.isoformat()):
            raise SwapError(f"{name} result is for {days}, not {as_of} -> {trade_date}")
    if buy.quality.get("data_snapshot") != hold.quality.get("data_snapshot"):
        raise SwapError("BUY and HOLD were computed from different TEJ snapshots")
    sha = pack_sha256(pack)
    for name, quality in (("HOLD", hold.quality), ("SELL", sell.quality)):
        if quality.get("datapack_sha256") != sha:
            raise SwapError(f"{name} result was made from another DataPack")


def compute_swap(
    buy: BuyResult,
    hold: HoldResult,
    sell: SellResult,
    pack: DataPack,
    pool: ResearchPool,
    cfg: ModuleConfig,
    previous: SwapState | None,
    *,
    as_of: date,
    trade_date: date,
    team_id: str,
    dates: pd.DatetimeIndex,
    closes: Mapping[str, float] | None = None,
    overrides: Overrides | None = None,
) -> SwapResult:
    """The day's full internal plan, checked as one batch.

    Daily (BUY in SIGNAL_BUY mode): the necessary sells, replacement and cash allocation, a
    compliance fill when the signals cannot keep 20 holdings or cash at most 24%, and at most
    one opportunity pair. Day 1 (an empty ledger with no previous state, BUY in INITIAL_BUILD
    mode): the initial build of 20 stocks with cash near 20%.

    closes: the official T-1 closes (the pipeline's PortfolioContext.prev_close), which the
    D-Plan's order formula will use. A stock not held is then priced at its official close
    instead of TEJ's, and every difference is listed in quality["price_differences"].

    overrides: the review stage's checked choices (see Overrides). An override the rules do not
    allow raises SwapError.
    """
    _verify_inputs(buy, hold, sell, pack, as_of=as_of, trade_date=trade_date)
    p = cfg.parameters
    fingerprint = config_fingerprint(
        [
            buy.quality["config_sha256"],
            hold.quality["config_sha256"],
            sell.quality["trim_config_sha256"],
            sell.quality["config_sha256"],
            cfg.sha256,
        ],
        pool,
    )
    quality: dict[str, Any] = {
        "as_of": as_of.isoformat(),
        "trade_date": trade_date.isoformat(),
        "config_version": cfg.version,
        "config_fingerprint": fingerprint,
        "data_snapshot": buy.quality["data_snapshot"],
        "datapack_sha256": pack_sha256(pack),
        "mode": buy.quality.get("mode"),
        "active_share": "NOT_EVALUATED: run dplan.quant.compliance.check_plan",
        "integration_required": True,
    }
    header = {"version": cfg.version, "team_id": team_id, "as_of_date": as_of}
    empty = SwapResult(
        pd.DataFrame(columns=PLAN_COLUMNS), pd.DataFrame(), SwapState(**header), quality
    )

    if not hold.state.usable or not sell.state.usable or pack.account is None:
        quality["ledger"] = "UNKNOWN"  # keep the last known observations; invent no exits
        empty.state = SwapState(
            **header,
            usable=False,
            config_fingerprint=fingerprint,
            positions=previous.positions if previous else {},
            pairs=previous.pairs if previous else {},
        )
        return empty
    link, _ = continuity(previous, as_of=as_of, team_id=team_id, version=cfg.version, dates=dates)
    quality["state"] = link
    prior: dict[str, SwapPosition] = {}
    prior_pairs: dict[str, int] = {}
    if previous is not None and link != "FIRST":
        if previous.config_fingerprint != fingerprint:
            raise StateError("previous SWAP state was made with other settings or another pool")
        missing = sorted(set(pool.codes) - set(previous.positions))
        if missing:
            raise StateError(f"previous SWAP state lacks {len(missing)} pool stocks: {missing[:5]}")
        prior, prior_pairs = previous.positions, previous.pairs

    h = hold.signals
    current = {c: int(q) for c, q in h["shares"].items()} if not h.empty else {}

    # Observations and cooldown (§4, §5.1, §10).
    positions: dict[str, SwapPosition] = {}
    for code in sorted({*pool.codes, *current}):
        before = prior.get(code, SwapPosition())
        shares = current.get(code, 0)
        if shares > 0:
            seen = (
                before.held_observations + 1
                if link == "CONTINUOUS" and before.last_actual_shares > 0
                else 1
            )
            positions[code] = SwapPosition(last_actual_shares=shares, held_observations=seen)
        elif before.last_actual_shares > 0:
            positions[code] = SwapPosition(exit_age=0)  # the shares went to zero: cooldown starts
        elif before.exit_age is not None:
            positions[code] = SwapPosition(exit_age=before.exit_age + 1)
        else:
            positions[code] = SwapPosition()
    state = SwapState(**header, config_fingerprint=fingerprint, positions=positions)

    first_day = not current and link == "FIRST"
    mode = buy.quality.get("mode")
    if first_day and mode != "INITIAL_BUILD":
        quality["initial_build"] = INITIAL_BUILD_REQUIRED  # day 1 is not a swap (§10)
        empty.state = state
        return empty
    if mode != ("INITIAL_BUILD" if first_day else "SIGNAL_BUY"):
        raise SwapError(
            f"BUY ran in {mode} mode: INITIAL_BUILD is only for the first, all-cash day"
        )

    # 1. The base: SELL's combined plan, less the sells the review delays.
    o = overrides or Overrides()
    _check_overrides(o, hold, sell)
    base = {c: int(q) for c, q in sell.plan["target_shares"].items() if c not in o.delay}
    sold = set(sell.plan.index)
    signals = sell.signals
    pending = set()
    if "pending_exit" in signals:
        pending = set(signals.index[signals["pending_exit"].fillna(False).astype(bool)])
    blocked = list(sell.quality.get("blocked", []))

    # 2. Prices, groups, the buyable set (BUY candidates) and the fill set (eligible stocks).
    bs = buy.signals
    nav = float(pack.account.nav_tradable)
    prices = {c: float(h.loc[c, "official_close_price"]) for c in current}
    review_trims = set()
    for code, weight in o.reduce.items():  # the review's cuts, keeping at least one lot
        cut = lots_down(weight * nav / prices[code])
        if cut and current[code] > LOT:
            base[code] = max(LOT, current[code] - cut)
            sold.add(code)
            review_trims.add(code)
    not_today = {*o.exclude, *o.delay, *o.reduce}
    groups = dict(pool.group_of)
    q = q_rank(bs["S"].where(bs["eligible"]))
    buyable: dict[str, Buyable] = {}
    fillable: dict[str, Buyable] = {}
    excluded: dict[str, str] = {}
    price_differences: dict[str, dict[str, float]] = {}
    for code, r in bs[bs["eligible"]].iterrows():
        age = positions[code].exit_age if code in positions else None
        tej = float(r["raw_close_asof"])
        price = prices.get(code, closes.get(code, tej) if closes else tej)
        if abs(price - tej) > 1e-6:
            price_differences[code] = {"official": price, "tej": tej}
        why = ""
        if code in not_today:
            why = "not bought today: review"
        elif code in sold:
            why = "sold or trimmed today"
        elif code in pending:
            why = "exit intent pending"
        elif age is not None and age < p["reentry_cooldown_days"]:
            why = f"re-entry cooldown, day {age}"
        elif not (price > 0 and r["amount_twd_asof"] > 0):
            why = "no price or traded value"
        elif current.get(code, 0) % LOT:
            why = "odd-lot holding: the formula cannot keep the odd shares"
        elif code in current and h.loc[code, "status"] != HOLD:
            why = f"held with status {h.loc[code, 'status']}"
        if why:
            if r["candidate"]:
                excluded[code] = why
            continue
        if r["candidate"]:
            pref = float(r["buy_preference"]) * o.preference.get(code, 1.0)
            buyable[code] = _buyable(r, price, pref, groups.get(code), nav, cfg)
        fillable[code] = _buyable(r, price, max(float(q[code]), 0.01), groups.get(code), nav, cfg)
    quality["buyable"] = sorted(buyable)
    quality["excluded_buys"] = excluded
    quality["price_differences"] = price_differences
    all_prices = {**prices, **{c: b.price for c, b in fillable.items()}}
    book = {"cash": pack.account.cash, "nav": nav}
    wished: dict[str, tuple[Buyable, int]] = {}
    review_notes: list[str] = []
    for code, weight in o.add.items():  # the review's adds to healthy holdings
        if code not in bs.index or not bool(bs.loc[code, "eligible"]):
            review_notes.append(f"REVIEW_ADD {code}: no complete BUY data, not added")
            continue
        b = _buyable(bs.loc[code], prices[code], 0.01, groups.get(code), nav, cfg)
        wished[code] = (b, lots_down(weight * nav / prices[code]))

    def plan_for(
        base: dict[str, int], forced: dict[str, int] | None = None
    ) -> tuple[Allocation, set[str], BasketCheck]:
        """Signal allocation, then the compliance fill if the signals are not enough."""
        if first_day:
            build = allocate(
                current, base, buyable, prices, groups, **book, cfg=cfg,
                min_holdings=p["initial_build_holdings"], cash_target=p["target_cash_ratio"],
                spread_new=False, wished=wished,
            )  # fmt: skip
            return build, set(), _check(current, build.target, all_prices, groups, **book, cfg=cfg)
        alloc = allocate(
            current, base, buyable, prices, groups, **book, cfg=cfg,
            min_holdings=INTERNAL_LIMITS.min_holdings, cash_target=p["target_cash_ratio"],
            forced=forced, wished=wished,
        )  # fmt: skip
        check = _check(current, alloc.target, all_prices, groups, **book, cfg=cfg)
        short = check.holdings_after < INTERNAL_LIMITS.min_holdings
        if alloc.problems or not (short or check.cash_ratio > p["compliance_cash_ratio"]):
            return alloc, set(), check
        fill = allocate(
            current, alloc.target, fillable, prices, groups, **book, cfg=cfg,
            min_holdings=INTERNAL_LIMITS.min_holdings, cash_target=p["compliance_cash_ratio"],
            spread_new=False,
        )  # fmt: skip
        fill.steps += alloc.steps
        signal = {c for c, n in alloc.target.items() if n > current.get(c, 0)}
        filled = {c for c, n in fill.target.items() if n > alloc.target.get(c, 0)} - signal
        return fill, filled, _check(current, fill.target, all_prices, groups, **book, cfg=cfg)

    # 3. Necessary plan: replacement, cash allocation and, if needed, the compliance fill.
    alloc, filled, check = plan_for(base)
    necessary_ok = check.ok and not alloc.problems and not blocked

    # 4. Opportunity pairs (§5).
    cost_rate = 2 * float(COMMISSION_RATE) + float(TAX_RATE) + 2 * p["slippage_buffer_each_side"]
    pair_rows = []
    if cost_rate <= p["max_pair_cost_rate"] and not first_day:
        for old, shares in current.items():
            r = h.loc[old]
            if not (
                shares > 0
                and shares % LOT == 0
                and positions[old].held_observations >= p["min_observed_holding_days"]
                and bool(r["ready"])
                and not bool(r["hard_risk"])
                and r["status"] in OPPORTUNITY_STATUSES
                and old in bs.index
                and pd.notna(q.get(old))
                and not bool(bs.loc[old, "candidate"])
                and old not in sold
                and old not in pending
                and shares * prices[old] / nav <= p["max_opportunity_sell_weight"]
                and shares * prices[old]
                <= p["max_amount_participation"] * bs.loc[old, "amount_twd_asof"]
            ):
                continue
            for new in buyable:
                gap = q[new] - q[old]
                if current.get(new, 0) == 0 and gap >= p["rank_gap_min"]:
                    key = f"{old}>{new}"
                    streak = prior_pairs.get(key, 0) + 1 if link == "CONTINUOUS" else 1
                    pair_rows.append(
                        {
                            "pair": key, "old": old, "new": new, "delta_q": gap,
                            "S_old": bs.loc[old, "S"], "S_new": bs.loc[new, "S"],
                            "streak": streak, "cost_rate": cost_rate,
                            "confirmed": streak >= p["pair_confirm_days"],
                        }
                    )  # fmt: skip
    pairs = pd.DataFrame(pair_rows)
    state.pairs = {r["pair"]: r["streak"] for r in pair_rows}

    chosen = None
    if not pairs.empty:
        pairs = pairs.sort_values(["delta_q", "S_new", "pair"], ascending=[False, False, True])
        pairs["selected"], pairs["reason"] = False, ""
        pairs.loc[~pairs["confirmed"], "reason"] = "needs another day of confirmation"
        for i, r in pairs[pairs["confirmed"]].iterrows():
            if o.reject_swap:
                pairs.loc[i, "reason"] = "rejected by the review"
                continue
            if not necessary_ok:
                pairs.loc[i, "reason"] = "necessary plan not ready"
                continue
            if chosen is not None:
                pairs.loc[i, "reason"] = "one pair a day"
                continue
            trial, trial_filled, trial_check = plan_for(
                {**base, r["old"]: 0}, forced={r["new"]: buyable[r["new"]].min_shares}
            )
            if trial_check.ok and not trial.problems:
                chosen, alloc, filled, check = r, trial, trial_filled, trial_check
                pairs.loc[i, ["selected", "reason"]] = [True, "selected"]
            else:
                why = trial.problems + trial_check.problems
                pairs.loc[i, "reason"] = "batch not feasible: " + "; ".join(why)

    # 5. The plan: one row per stock whose shares change.
    rows = {}
    # A group over its cap can only come from price drift (no buy is allowed to cause it), and
    # the 30% group cap is our own risk limit, not a competition rule: report it, do not block.
    advisories = [x for x in check.problems if x.startswith(GROUP_CAP_PROBLEM)]
    problems = [x for x in check.problems if not x.startswith(GROUP_CAP_PROBLEM)]
    problems += alloc.problems + [f"BLOCKED_EXIT: {b}" for b in blocked]
    nav_int = round(pack.account.nav_tradable)
    for code in sorted({*current, *alloc.target}):
        now, then = current.get(code, 0), alloc.target.get(code, 0)
        if now == then:
            continue
        if chosen is not None and code == chosen["old"]:
            action, origin, weight = "SELL_ALL", OPPORTUNITY_OUT, 0.0
        elif code in review_trims:
            action, origin = "TRIM", REVIEW_TRIM
            weight = encode_weight(
                then, all_prices[code], nav_int, OFFICIAL_LIMITS.weight_cap(code)
            )
            if weight is None:
                problems.append(f"REVIEW_WEIGHT_ENCODING: {code}")
        elif code in sell.plan.index:
            action = sell.plan.loc[code, "action"]
            origin = RISK_EXIT if action == "SELL_ALL" else RISK_TRIM
            weight = float(sell.plan.loc[code, "target_weight"])
        else:
            action = "BUY" if now == 0 else "ADD"
            if first_day:
                origin = INITIAL_BUILD
            elif chosen is not None and code == chosen["new"]:
                origin = OPPORTUNITY_IN
            elif code in wished:
                origin = REVIEW_ADD
            else:
                origin = COMPLIANCE_FILL if code in filled else ALLOCATION
            weight = encode_weight(
                then, all_prices[code], nav_int, OFFICIAL_LIMITS.weight_cap(code)
            )
            if weight is None:
                problems.append(f"REVIEW_WEIGHT_ENCODING: {code}")
        rows[code] = {
            "action": action, "origin": origin, "group_id": groups.get(code),
            "price": all_prices[code], "shares": now, "target_shares": then,
            "order_shares": then - now, "target_weight": weight,
        }  # fmt: skip
    plan = pd.DataFrame.from_dict(rows, orient="index", columns=PLAN_COLUMNS[:-1])
    for code, (_, shares) in wished.items():
        got = alloc.target.get(code, 0) - current.get(code, 0)
        if got < shares:
            review_notes.append(f"REVIEW_ADD {code}: {got:,} of {shares:,} shares fit the limits")
    advisories += review_notes
    ready = not problems
    plan["plan_ready"] = ready

    # Net exposure reference (§9): z = (B - X) / N.
    z = (check.buy_amount - check.sell_amount) / nav
    hold_band = OFFICIAL_LIMITS.hold_tolerance_pct
    quality.update(
        allocation_steps=alloc.steps,
        compliance_fill=sorted(filled),
        opportunity_pair=None if chosen is None else chosen["pair"],
        net_exposure=z,
        intent="hold" if abs(z) <= hold_band else "increase" if z > 0 else "reduce",
        basket={
            "buy_amount": check.buy_amount,
            "sell_amount": check.sell_amount,
            "fee": check.fee,
            "tax": check.tax,
            "cash_ratio_after": check.cash_ratio,
            "holdings_after": check.holdings_after,
        },
        problems=problems,
        advisories=advisories,
        overrides=o.model_dump(),
        plan_ready=ready,
    )
    return SwapResult(plan, pairs, state, quality)


def locked_sells(hold: HoldResult, sell: SellResult) -> set[str]:
    """Today's sells no review may delay: hard-risk exits and cuts back under the cap."""
    h, s = hold.signals, sell.signals
    locked = set()
    for code in sell.plan.index:
        hard = "HARD_RISK" in str(s.loc[code, "trigger_reason"]) if code in s.index else False
        over = bool(h.loc[code, "over_weight"]) if code in h.index else False
        if hard or over:
            locked.add(code)
    return locked


def _check_overrides(o: Overrides, hold: HoldResult, sell: SellResult) -> None:
    h = hold.signals
    bad = [c for c in o.delay if c not in sell.plan.index or c in locked_sells(hold, sell)]
    if bad:
        raise SwapError(f"cannot delay {bad}: not a delayable sell today")
    both = set(o.add) & set(o.reduce)
    if both:
        raise SwapError(f"cannot both add and reduce {sorted(both)}")
    for code in [*o.add, *o.reduce]:
        ok = (
            code in h.index
            and h.loc[code, "status"] == HOLD
            and int(h.loc[code, "shares"]) % LOT == 0
            and code not in sell.plan.index
        )
        if not ok:
            raise SwapError(f"{code}: add and reduce apply to healthy whole-lot holdings only")
    if any(not 0 < m for m in o.preference.values()):
        raise SwapError("preference multipliers must be positive")
