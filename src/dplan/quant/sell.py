"""SELL module: exit a holding completely once it meets an exit condition [code].

Spec: docs/spec/SELL-v1.0-EXCEL106.md. Reads the same day's HOLD and TRIM results and the DataPack;
the severity D is TRIM's (same weights, from trim_module_config.json).

Three ways to an exit intent (§4):
    hard risk (HOLD's HardRisk)                                              at once
    severe:   A and D >= 0.60 and RM20 < 0 and p < MA20 and (H~ < 0 or F < 0)  2 days in a row
    post-trim: A and top trim done and RM20 < 0 and p < MA20 and K < 0.05       2 days in a row
    with A = HOLD ready, status REVIEW_RISK, not healthy.

"Top trim done" uses the official shares: level-3 episode, no reconcile pending, the shares at
or below the level-3 target and at least one lot below the anchor. An intent stays until it is
filled or two healthy days cancel it (§5); unknown days neither cancel it nor count as healthy.
A sell-all is target 0 and every tradable share (one lot can go too), but only for whole lots
(§6). Exits are confirmed only by a complete ledger without the shares (§7).

The SELL_ALL candidates and the TRIMs of the other stocks form one sell plan (§8), checked as a
batch (§9). It is an internal plan, not an order: SWAP and the integration come later.
"""

from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd
from pydantic import BaseModel, ConfigDict

from dplan.core.limits import INTERNAL_LIMITS
from dplan.datapack import DataPack
from dplan.quant.basket import precheck
from dplan.quant.config import ModuleConfig
from dplan.quant.hold import HoldResult
from dplan.quant.state import Continuity, ModuleState, continuity, pack_sha256
from dplan.quant.trim import TrimPosition, TrimResult, severity, strategic_target

NO_SELL = "NO_SELL"
EXIT_WATCH = "EXIT_WATCH"
SELL_ALL_CANDIDATE = "SELL_ALL_CANDIDATE"
EXIT_CONFIRMED = "EXIT_CONFIRMED"
EXIT_CANCELLED = "EXIT_CANCELLED"
UNKNOWN = "UNKNOWN"
REVIEW_POSITION_CHANGE = "REVIEW_POSITION_CHANGE"
ODD_LOT_SELL_ALL_CONFLICT = "ODD_LOT_SELL_ALL_CONFLICT"
REVIEW_UNIVERSE = "REVIEW_UNIVERSE"

HARD_RISK = "HARD_RISK"
SEVERE_WEAKNESS = "SEVERE_WEAKNESS"
POST_TRIM_WEAKNESS = "POST_TRIM_WEAKNESS"


class SellError(Exception):
    """The HOLD and TRIM results do not belong to the same day or DataPack."""


class SellPosition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pending_exit: bool = False
    severe_streak: int = 0
    post_trim_streak: int = 0
    recovery_streak: int = 0
    last_actual_shares: int = 0
    trigger_reason: str = ""  # what first created the pending intent
    last_status: str = NO_SELL


class SellState(ModuleState):
    positions: dict[str, SellPosition] = {}


@dataclass
class SellResult:
    signals: pd.DataFrame  # one row per tradable holding, plus confirmed exits
    plan: pd.DataFrame  # combined_sell_plan: one row per stock with a positive sell
    state: SellState
    quality: dict[str, Any] = field(default_factory=dict)

    @property
    def candidates(self) -> pd.DataFrame:
        return self.signals[self.signals["status"] == SELL_ALL_CANDIDATE]


def top_trim_done(
    trim: TrimPosition | None, shares: int, trim_cfg: ModuleConfig
) -> tuple[bool, int | None]:
    """Whether the level-3 trim is in the official shares, and the level-3 target (§4.3)."""
    if trim is None or not trim.episode_active or trim.anchor_shares is None:
        return False, None
    target = strategic_target(trim.anchor_shares, 3, trim_cfg)
    done = (
        trim.cumulative_level == 3
        and not trim.reconcile_required
        and 0 < shares <= target
        and trim.anchor_shares - shares >= trim_cfg.p("lot_size")
    )
    return done, target


def judge_position(
    previous: SellPosition | None,
    row: pd.Series,
    trim: TrimPosition | None,
    *,
    link: Continuity,
    cfg: ModuleConfig,
    trim_cfg: ModuleConfig,
) -> tuple[SellPosition, dict[str, Any]]:
    """Today's exit decision for one holding and its next state."""
    p = cfg.parameters
    shares = int(row["shares"])
    pos = (previous or SellPosition()).model_copy()
    out: dict[str, Any] = {
        "proposed_target_shares": shares,
        "proposed_sell_shares": 0,
        "target_weight": None,
    }

    def finish(status: str, reason: str) -> tuple[SellPosition, dict[str, Any]]:
        pos.last_actual_shares = shares
        pos.last_status = status
        out.update(
            status=status,
            reason=reason,
            pending_exit=pos.pending_exit,
            severe_streak=pos.severe_streak,
            post_trim_streak=pos.post_trim_streak,
            recovery_streak=pos.recovery_streak,
            trigger_reason=pos.trigger_reason,
        )
        return pos, out

    if row["hold_status"] == "REVIEW_UNIVERSE":
        return finish(REVIEW_UNIVERSE, "holding outside the 106-stock pool")

    ready, healthy, hard = bool(row["ready"]), bool(row["healthy"]), bool(row["hard_risk"])
    known = ready and link != "GAP"  # a gap never extends an ordinary streak
    d = severity(row, trim_cfg)
    weak_review = ready and row["hold_status"] == "REVIEW_RISK" and not healthy  # A
    falling = ready and row["rm20"] < 0 and row["ma_distance_atr"] < 0
    severe = (
        weak_review
        and pd.notna(d)
        and d >= p["severe_score_min"]
        and falling
        and (row["H_tilde"] < 0 or row["F"] < 0)
    )
    done, top_target = top_trim_done(trim, shares, trim_cfg)
    post = weak_review and done and falling and row["hold_score"] < p["post_trim_score_max"]
    pos.severe_streak = pos.severe_streak + 1 if known and severe else 0
    pos.post_trim_streak = pos.post_trim_streak + 1 if known and post else 0
    out.update(
        severity=d,
        severe_condition=bool(severe),
        post_trim_complete=done,
        post_trim_target_shares=top_target,
        post_trim_condition=bool(post),
    )

    triggers = []
    if hard:
        triggers.append(HARD_RISK)
    if pos.severe_streak >= p["severe_confirm_days"]:
        triggers.append(SEVERE_WEAKNESS)
    if pos.post_trim_streak >= p["post_trim_confirm_days"]:
        triggers.append(POST_TRIM_WEAKNESS)
    out["today_triggers"] = "+".join(triggers)
    if triggers:
        if not pos.pending_exit:
            pos.trigger_reason = "+".join(triggers)
        pos.pending_exit, pos.recovery_streak = True, 0
    elif pos.pending_exit:
        pos.recovery_streak = pos.recovery_streak + 1 if known and healthy else 0

    if previous is not None and previous.pending_exit and shares > previous.last_actual_shares:
        return finish(
            REVIEW_POSITION_CHANGE,
            f"shares rose {previous.last_actual_shares} -> {shares} under an exit intent",
        )
    if pos.pending_exit and not triggers and pos.recovery_streak >= p["recovery_days"]:
        pos = SellPosition()
        return finish(EXIT_CANCELLED, "two healthy days cancel the exit intent")
    if pos.pending_exit:
        if row["ledger_note"] != "" or pd.isna(row["official_close_price"]):
            return finish(UNKNOWN, f"exit intent kept; {row['ledger_note'] or 'no official price'}")
        if shares % p["lot_size"]:
            return finish(
                ODD_LOT_SELL_ALL_CONFLICT, f"{shares} shares is not whole lots: no legal sell-all"
            )
        out.update(proposed_target_shares=0, proposed_sell_shares=shares, target_weight=0.0)
        return finish(SELL_ALL_CANDIDATE, f"exit intent ({pos.trigger_reason})")
    if not known:
        return finish(UNKNOWN, "STATE_GAP" if link == "GAP" else "data incomplete")
    if pos.severe_streak or pos.post_trim_streak:
        return finish(EXIT_WATCH, "exit condition on its first day: needs confirmation")
    return finish(NO_SELL, f"HOLD status {row['hold_status']}")


def combine(signals: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """The combined sell plan (§8): SELL_ALL over TRIM, at most one row per stock.

    signals: the SELL rows joined with TRIM's `trim_candidate`, `trim_target_shares`,
    `trim_target_weight`. Returns the plan and the stocks whose exit intent has no legal
    quantity today (their TRIM is suppressed too; the integration must handle them).
    """
    rows, blocked = {}, []
    for code, r in signals.iterrows():
        if r["status"] == SELL_ALL_CANDIDATE:
            rows[code] = ("SELL_ALL", r["shares"], 0, 0.0)
        elif r["pending_exit"]:
            blocked.append(f"{code} {r['status']}")
        elif r["trim_candidate"]:
            rows[code] = ("TRIM", r["shares"], r["trim_target_shares"], r["trim_target_weight"])
    columns = ["action", "shares", "target_shares", "target_weight"]
    plan = pd.DataFrame.from_dict(rows, orient="index", columns=columns)
    plan["sell_shares"] = plan["shares"] - plan["target_shares"]
    return plan, blocked


def compute_sell(
    hold: HoldResult,
    trim: TrimResult,
    pack: DataPack,
    cfg: ModuleConfig,
    trim_cfg: ModuleConfig,
    previous: SellState | None,
    *,
    as_of: date,
    trade_date: date,
    team_id: str,
    dates: pd.DatetimeIndex,
) -> SellResult:
    """Exit decisions for every tradable holding, the combined sell plan and its precheck."""
    for name, result in (("HOLD", hold), ("TRIM", trim)):
        days = (result.quality.get("as_of"), result.quality.get("trade_date"))
        if days != (as_of.isoformat(), trade_date.isoformat()):
            raise SellError(f"{name} result is for {days}, not {as_of} -> {trade_date}")
        if result.quality.get("datapack_sha256") != pack_sha256(pack):
            raise SellError(f"{name} result was made from another DataPack")
    quality: dict[str, Any] = {
        "as_of": as_of.isoformat(),
        "trade_date": trade_date.isoformat(),
        "config_version": cfg.version,
        "config_sha256": cfg.sha256,
        "trim_config_sha256": trim_cfg.sha256,
        "datapack_sha256": pack_sha256(pack),
        "active_share": "NOT_EVALUATED",
        "integration_required": True,
    }
    empty_plan = combine(pd.DataFrame(columns=["status", "pending_exit", "trim_candidate"]))[0]
    if not hold.state.usable or pack.account is None:
        quality["ledger"] = "UNKNOWN"  # never record an exit as done on an unknown ledger
        kept = previous.positions if previous else {}
        state = SellState(
            version=cfg.version, team_id=team_id, as_of_date=as_of, usable=False, positions=kept
        )
        return SellResult(pd.DataFrame(), empty_plan, state, quality)
    link, _ = continuity(previous, as_of=as_of, team_id=team_id, version=cfg.version, dates=dates)
    quality["state"] = link
    prior = previous.positions if previous and link != "FIRST" else {}

    h = hold.signals
    rows, positions = {}, {}
    for code, row in h.rename(columns={"status": "hold_status"}).iterrows():
        positions[code], rows[code] = judge_position(
            prior.get(code),
            row,
            trim.state.positions.get(code),
            link=link,
            cfg=cfg,
            trim_cfg=trim_cfg,
        )
    # §7: an intent whose stock is gone from a complete ledger has been filled.
    confirmed = [c for c, pos in prior.items() if pos.pending_exit and c not in h.index]
    for code in confirmed:
        rows[code] = {
            "shares": 0,
            "status": EXIT_CONFIRMED,
            "reason": "no tradable shares left in the settled ledger",
            "pending_exit": False,
            "trigger_reason": prior[code].trigger_reason,
        }
    quality["exits_confirmed"] = confirmed

    s = pd.DataFrame.from_dict(rows, orient="index")
    if s.empty:
        state = SellState(version=cfg.version, team_id=team_id, as_of_date=as_of)
        return SellResult(s, empty_plan, state, quality)
    keep = ["shares", "official_close_price", "tradable_weight", "weight_cap", "hold_status"]
    judged = s.drop(columns="shares", errors="ignore")
    s = h.rename(columns={"status": "hold_status"})[keep].join(judged, how="outer")
    s["shares"] = s["shares"].fillna(0).astype(int)
    t = trim.signals.reindex(s.index)
    s["trim_status"] = t.get("status")
    s["trim_candidate"] = t.get("candidate", pd.Series(dtype=bool)).fillna(False).astype(bool)
    s["trim_target_shares"] = t.get("proposed_target_shares")
    s["trim_target_weight"] = t.get("target_weight")
    s["candidate"] = s["status"] == SELL_ALL_CANDIDATE

    plan, blocked = combine(s)
    quality["blocked"] = blocked
    current = {c: int(n) for c, n in h["shares"].items()}
    prices = {c: float(p) for c, p in h["official_close_price"].items() if pd.notna(p)}
    if len(prices) == len(current):
        check = precheck(
            current,
            {c: int(n) for c, n in plan["target_shares"].items()},
            prices,
            cash=pack.account.cash,
            nav=pack.account.nav_tradable,
            caps={c: float(h.loc[c, "weight_cap"]) for c in current},
            min_holdings=INTERNAL_LIMITS.min_holdings,
            max_holdings=INTERNAL_LIMITS.max_holdings,
            cash_max=INTERNAL_LIMITS.max_cash_pct,
        )
        quality["basket"] = {
            "sell_amount": check.sell_amount,
            "fee": check.fee,
            "tax": check.tax,
            "cash_ratio_after": check.cash_ratio,
            "holdings_after": check.holdings_after,
            "problems": check.problems,
        }
        basket_ok = check.ok
    else:
        quality["basket"] = {"problems": ["NOT_EVALUATED: a holding has no official price"]}
        basket_ok = False
    ready = basket_ok and not blocked
    problems = quality["basket"]["problems"] + [f"BLOCKED_EXIT: {b}" for b in blocked]
    s["basket_status"] = "OK" if ready else "; ".join(problems)
    s["plan_ready"] = s["candidate"] & ready
    plan["plan_ready"] = ready
    quality["statuses"] = s["status"].value_counts().to_dict()
    state = SellState(version=cfg.version, team_id=team_id, as_of_date=as_of, positions=positions)
    return SellResult(s, plan, state, quality)
