"""TRIM module: cut exposure step by step as a holding weakens [code].

Spec: docs/spec/TRIM-v1.0-EXCEL106.md. Reads the same day's HOLD result and the DataPack.

    D = 0.35 dK + 0.25 dP + 0.20 dM + 0.10 dH + 0.10 dF                    (§3)
    level 1 / 2 / 3 for D < 0.30 / < 0.60 / >= 0.60, cumulative cut 25% / 50% / 75% (§4)
    q_strategy = max(1000, anchor - 1000 floor(f anchor / 1000))

A trim episode starts the first day HOLD says REVIEW_RISK with complete data; its anchor is the
official share count of that day and stays fixed; its level only rises. Two healthy days (and no
overweight) close it. An overweight holding is cut to cap - 0.5% on its own, without waiting
(§5). Hard risk is handed to SELL (REVIEW_SELL), never answered with a partial trim.
Every target keeps at least one lot and is a whole number of lots (§6).
"""

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd
from pydantic import BaseModel, ConfigDict

from dplan.core.limits import INTERNAL_LIMITS
from dplan.datapack import DataPack
from dplan.quant.basket import encode_weight, lots_down, precheck
from dplan.quant.config import ModuleConfig
from dplan.quant.hold import HoldResult
from dplan.quant.state import Continuity, ModuleState, continuity, pack_sha256

TRIM_CANDIDATE = "TRIM_CANDIDATE"
TARGET_REACHED = "TARGET_REACHED"
NO_TRIM = "NO_TRIM"
NO_LOT_REDUCTION = "NO_LOT_REDUCTION"
REVIEW_SELL = "REVIEW_SELL"
ODD_LOT_REVIEW = "ODD_LOT_REVIEW"
REVIEW_SMALL_POSITION = "REVIEW_SMALL_POSITION"
REVIEW_POSITION_CHANGE = "REVIEW_POSITION_CHANGE"
REVIEW_WEIGHT_ENCODING = "REVIEW_WEIGHT_ENCODING"
REVIEW_UNIVERSE = "REVIEW_UNIVERSE"
UNKNOWN = "UNKNOWN"


class TrimError(Exception):
    """The HOLD result and the DataPack do not belong together."""


class TrimPosition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    episode_active: bool = False
    anchor_shares: int | None = None
    cumulative_level: int = 0
    recovery_streak: int = 0
    last_actual_shares: int = 0
    reconcile_required: bool = False
    last_status: str = NO_TRIM


class TrimState(ModuleState):
    positions: dict[str, TrimPosition] = {}


@dataclass
class TrimResult:
    signals: pd.DataFrame  # one row per tradable holding
    state: TrimState
    quality: dict[str, Any] = field(default_factory=dict)

    @property
    def candidates(self) -> pd.DataFrame:
        return self.signals[self.signals["status"] == TRIM_CANDIDATE]


def severity(row: pd.Series, cfg: ModuleConfig) -> float:
    """D in [0, 1] from the HOLD factors; NaN when one is missing."""
    p, w = cfg.parameters, cfg.w("severity")

    def clip(x: float) -> float:
        return min(1.0, max(0.0, x))

    parts = [row["hold_score"], row["ma_distance_atr"], row["rm20"], row["H_tilde"], row["F"]]
    if any(pd.isna(x) for x in parts):
        return float("nan")
    k, distance, rm20, h, f = (float(x) for x in parts)
    return (
        w["score"] * clip((p["hold_score_reference"] - k) / p["hold_score_scale"])
        + w["trend"] * clip(-distance / p["trend_break_scale_atr"])
        + w["momentum"] * clip(-rm20 / p["momentum_scale"])
        + w["sector"] * clip(-h)
        + w["flow"] * clip(-f)
    )


def level_of(d: float, cfg: ModuleConfig) -> int:
    low, high = cfg.p("severity_thresholds")
    return 1 if d < low else 2 if d < high else 3


def strategic_target(anchor: int, level: int, cfg: ModuleConfig) -> int:
    lot = cfg.p("lot_size")
    fraction = cfg.p("cumulative_fractions")[level - 1]
    return max(cfg.p("min_retained_lots") * lot, anchor - lot * math.floor(fraction * anchor / lot))


def plan_position(
    previous: TrimPosition | None,
    row: pd.Series,
    *,
    link: Continuity,
    nav: int,
    cfg: ModuleConfig,
) -> tuple[TrimPosition, dict[str, Any]]:
    """Today's trim decision for one holding and its next state."""
    lot = cfg.p("lot_size")
    shares = int(row["shares"])
    pos = (previous or TrimPosition()).model_copy()
    out: dict[str, Any] = {
        "severity": float("nan"),
        "desired_level": None,
        "strategic_target_shares": None,
        "cap_target_shares": None,
        "proposed_target_shares": shares,
        "proposed_sell_shares": 0,
        "target_weight": None,
    }

    def finish(status: str, reason: str) -> tuple[TrimPosition, dict[str, Any]]:
        pos.last_actual_shares = shares
        pos.last_status = status
        out.update(
            status=status,
            reason=reason,
            anchor_shares=pos.anchor_shares,
            cumulative_level=pos.cumulative_level,
            reconcile_required=pos.reconcile_required,
        )
        return pos, out

    if row["hold_status"] == "REVIEW_UNIVERSE":
        return finish(REVIEW_UNIVERSE, "holding outside the 106-stock pool")
    if bool(row["hard_risk"]):
        return finish(REVIEW_SELL, "hard risk: handed to the SELL module, not a partial trim")
    if pos.episode_active and previous is not None and shares > previous.last_actual_shares:
        pos.reconcile_required = True
    if pos.reconcile_required:
        if bool(row["healthy"]) and not bool(row["over_weight"]):
            pos.recovery_streak += 1
        else:
            pos.recovery_streak = 0
        if pos.recovery_streak >= cfg.p("recovery_days"):
            pos = TrimPosition()
            return finish(NO_TRIM, "position change reviewed and holding healthy again")
        return finish(REVIEW_POSITION_CHANGE, "shares rose during a trim episode: check first")

    ledger_ok = row["ledger_note"] == "" and pd.notna(row["official_close_price"])
    price = float(row["official_close_price"]) if ledger_ok else float("nan")

    # Strategic trim (§3-4): HOLD says REVIEW_RISK, data complete, not a healthy day.
    d = severity(row, cfg)
    trigger = (
        row["hold_status"] == "REVIEW_RISK"
        and bool(row["ready"])
        and not bool(row["healthy"])
        and pd.notna(d)
        and ledger_ok
        and link != "GAP"
    )
    targets = []
    if trigger:
        new_level = level_of(d, cfg)
        if not pos.episode_active:
            pos.episode_active, pos.anchor_shares, pos.cumulative_level = True, shares, new_level
            pos.recovery_streak = 0
        pos.cumulative_level = max(pos.cumulative_level, new_level)
        target = strategic_target(pos.anchor_shares, pos.cumulative_level, cfg)
        out.update(severity=d, desired_level=new_level, strategic_target_shares=target)
        targets.append(target)
    elif pos.episode_active:
        healthy = bool(row["healthy"]) and not bool(row["over_weight"])
        pos.recovery_streak = pos.recovery_streak + 1 if healthy else 0
        if pos.recovery_streak >= cfg.p("recovery_days"):
            pos = TrimPosition()

    # Overweight correction (§5): cap minus a buffer, independent of the strategy.
    cap = float(row["weight_cap"])
    if bool(row["over_weight"]) and ledger_ok:
        cap_target = lots_down(INTERNAL_LIMITS.weight_cap(str(row.name)) * nav / price)
        out["cap_target_shares"] = cap_target
        targets.append(cap_target)

    if not targets:
        if not ledger_ok:
            return finish(UNKNOWN, row["ledger_note"] or "no official price")
        if pos.episode_active:
            return finish(TARGET_REACHED, "trim episode open; nothing more to cut today")
        return finish(NO_TRIM, f"HOLD status {row['hold_status']}")

    target = min([shares, *targets])
    if shares % lot:
        return finish(ODD_LOT_REVIEW, f"{shares} shares is not whole lots: no legal partial trim")
    if target < cfg.p("min_retained_lots") * lot:
        return finish(REVIEW_SMALL_POSITION, "the cap cannot be met while keeping one lot")
    if target >= shares:
        if (
            trigger
            and pos.anchor_shares
            and strategic_target(pos.anchor_shares, pos.cumulative_level, cfg) >= pos.anchor_shares
        ):
            return finish(NO_LOT_REDUCTION, "the cut rounds down to less than one lot")
        return finish(TARGET_REACHED, "already at or below the episode target; never buy back")
    weight = encode_weight(target, price, nav, cap)
    if weight is None:
        return finish(REVIEW_WEIGHT_ENCODING, f"no weight gives back {target} shares under the cap")
    out.update(
        proposed_target_shares=target, proposed_sell_shares=shares - target, target_weight=weight
    )
    why = (
        "over the cap"
        if out["cap_target_shares"] == target
        else f"level {pos.cumulative_level} trim"
    )
    return finish(TRIM_CANDIDATE, why)


def compute_trim(
    hold: HoldResult,
    pack: DataPack,
    cfg: ModuleConfig,
    previous: TrimState | None,
    *,
    as_of: date,
    trade_date: date,
    team_id: str,
    dates: pd.DatetimeIndex,
) -> TrimResult:
    """Trim proposals for every tradable holding, plus the whole-batch precheck."""
    quality: dict[str, Any] = {
        "as_of": as_of.isoformat(),
        "trade_date": trade_date.isoformat(),
        "config_version": cfg.version,
        "config_sha256": cfg.sha256,
        "hold_ledger": hold.quality.get("ledger"),
        "datapack_sha256": pack_sha256(pack),
    }
    if hold.quality.get("datapack_sha256") != quality["datapack_sha256"]:
        raise TrimError("the HOLD result was made from another DataPack")
    if not hold.state.usable or pack.account is None:
        kept = previous.positions if previous else {}
        state = TrimState(
            version=cfg.version, team_id=team_id, as_of_date=as_of, usable=False, positions=kept
        )
        return TrimResult(pd.DataFrame(), state, quality)
    link, _ = continuity(previous, as_of=as_of, team_id=team_id, version=cfg.version, dates=dates)
    quality["state"] = link
    if hold.signals.empty:
        return TrimResult(
            pd.DataFrame(),
            TrimState(version=cfg.version, team_id=team_id, as_of_date=as_of),
            quality,
        )

    nav = round(pack.account.nav_tradable)
    rows, positions = {}, {}
    for code, row in hold.signals.rename(columns={"status": "hold_status"}).iterrows():
        prior = previous.positions.get(code) if previous and link != "FIRST" else None
        positions[code], rows[code] = plan_position(prior, row, link=link, nav=nav, cfg=cfg)
    plan = pd.DataFrame.from_dict(rows, orient="index")
    s = hold.signals[["shares", "official_close_price", "tradable_weight", "weight_cap"]].join(plan)
    s["candidate"] = s["status"] == TRIM_CANDIDATE

    current = {c: int(n) for c, n in s["shares"].items()}
    target = {c: int(s.loc[c, "proposed_target_shares"]) for c in s.index[s["candidate"]]}
    prices = {c: float(p) for c, p in s["official_close_price"].items() if pd.notna(p)}
    if len(prices) == len(current):
        check = precheck(
            current,
            target,
            prices,
            cash=pack.account.cash,
            nav=pack.account.nav_tradable,
            caps={c: float(s.loc[c, "weight_cap"]) for c in current},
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
    s["basket_status"] = "OK" if basket_ok else "; ".join(quality["basket"]["problems"])
    s["plan_ready"] = s["candidate"] & basket_ok
    quality["active_share"] = "NOT_EVALUATED"
    quality["statuses"] = s["status"].value_counts().to_dict()
    state = TrimState(version=cfg.version, team_id=team_id, as_of_date=as_of, positions=positions)
    return TrimResult(s, state, quality)
