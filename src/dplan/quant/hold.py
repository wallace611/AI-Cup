"""HOLD module: keep holdings that still lead; give a pullback a bounded watch [code].

Spec: docs/spec/HOLD-v1.0-EXCEL106.md.

Only the official DataPack holdings with shares > 0 are judged; the 106-stock pool is the
background for the shared factors, which come from the BUY run of the same day (H~, M, F, G).

    P = 0.60 clip((p - MA20) / (2 ATR)) + 0.40 clip((MA20 - MA20[t-5]) / ATR)      (§4)
    K = 0.35 M + 0.30 P + 0.20 H~ + 0.10 F + 0.05 G                               (§5)
    Weak     = K <= -0.10  or  (p < MA20 and RM20 <= 0)                           (§6)
    Healthy  = K >= 0.05 and p >= MA20 - 0.5 ATR and not Weak and not HardRisk
    HardRisk = p < MA20 - 2 ATR  or  (Peak20 - p >= 3 ATR and p < MA20)           (§7)

A weak holding opens an observation episode: HOLD_GRACE for up to 3 trading days, then
REVIEW_RISK until 2 consecutive healthy days close the episode (§8). Hard risk is REVIEW_RISK at
once and needs the same 2 healthy days to clear. HOLD and HOLD_GRACE keep the shares unchanged;
every other status hands the holding to the TRIM / SELL / compliance logic.
"""

from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict

from dplan.core.limits import OFFICIAL_LIMITS
from dplan.datapack import DataPack
from dplan.quant.config import ModuleConfig
from dplan.quant.data import TejData, snapshot_id
from dplan.quant.pool import ResearchPool
from dplan.quant.state import Continuity, ModuleState, continuity, pack_sha256

HOLD = "HOLD"
HOLD_GRACE = "HOLD_GRACE"
REVIEW_RISK = "REVIEW_RISK"
REVIEW_COMPLIANCE = "REVIEW_COMPLIANCE"
REVIEW_UNIVERSE = "REVIEW_UNIVERSE"
UNKNOWN = "UNKNOWN"
APPROVED = {HOLD, HOLD_GRACE}


class HoldError(Exception):
    """The DataPack and the requested day do not belong together."""


class HoldPosition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    episode_active: bool = False
    episode_age: int = 0
    recovery_streak: int = 0
    risk_latched: bool = False
    last_status: str = HOLD


class HoldState(ModuleState):
    positions: dict[str, HoldPosition] = {}


@dataclass
class HoldResult:
    signals: pd.DataFrame  # one row per tradable holding
    state: HoldState  # write as next_hold_state.json
    quality: dict[str, Any] = field(default_factory=dict)


# --- The state machine (§8) --------------------------------------------------------------------


@dataclass(frozen=True)
class DaySignal:
    known: bool  # today's data is complete and the state continues without a gap
    healthy: bool
    weak: bool
    hard_risk: bool


def step(
    previous: HoldPosition | None, today: DaySignal, *, elapsed: int, cfg: ModuleConfig
) -> tuple[HoldPosition, str]:
    """One trading day of the observation state machine for one holding.

    previous is None on the first evaluation of a holding. elapsed counts the trading days since
    the previous state (1 normally; more after a gap, so missing days still age an episode).
    """
    first = previous is None
    pos = (previous or HoldPosition()).model_copy()
    if pos.episode_active:
        pos.episode_age += max(elapsed, 1)
    if today.hard_risk:
        pos.risk_latched = True

    opens = today.known and not today.hard_risk and (today.weak or (first and not today.healthy))
    if not pos.episode_active and opens:
        pos.episode_active, pos.episode_age, pos.recovery_streak = True, 1, 0
    elif pos.episode_active or pos.risk_latched:
        if today.known and today.healthy:
            pos.recovery_streak += 1
        else:
            pos.recovery_streak = 0
        if pos.recovery_streak >= cfg.p("recovery_days") and not today.hard_risk:
            pos = HoldPosition()  # recovered: episode and latch cleared

    if today.hard_risk or pos.risk_latched:
        status = REVIEW_RISK
    elif not today.known:
        status = UNKNOWN
    elif pos.episode_active:
        status = REVIEW_RISK if pos.episode_age > cfg.p("grace_days") else HOLD_GRACE
    else:
        status = HOLD
    pos.last_status = status
    return pos, status


# --- Factors -----------------------------------------------------------------------------------


def _trend(data: TejData, codes: list[str], as_of: date, cfg: ModuleConfig) -> pd.DataFrame:
    p = cfg.parameters
    ma_n, atr_n, slope_n, peak_n = (
        p["ma_window"],
        p["atr_window"],
        p["slope_window"],
        p["peak_window"],
    )
    close = data.panel("close_adj", until=as_of)[codes]
    high = data.panel("high_adj", until=as_of)[codes]
    low = data.panel("low_adj", until=as_of)[codes]
    prev = close.shift(1)
    tr = np.maximum.reduce(
        [(high - low).to_numpy(), (high - prev).abs().to_numpy(), (low - prev).abs().to_numpy()]
    )
    tr = pd.DataFrame(tr, index=close.index, columns=codes)
    window = close.iloc[-(ma_n + slope_n) :]
    complete = window.notna().all() & tr.iloc[-atr_n:].notna().all()
    ma20 = close.iloc[-ma_n:].mean()
    ma20_lag = close.iloc[-ma_n - slope_n : -slope_n].mean()
    atr = tr.iloc[-atr_n:].mean()
    out = pd.DataFrame(
        {
            "close_adj": close.iloc[-1],
            "ma20": ma20,
            "ma20_lag": ma20_lag,
            "atr20": atr.where(atr > 0),
            "peak_close": close.iloc[-peak_n:].max(),
        }
    ).where(complete, other=np.nan)
    out["ma_distance_atr"] = (out["close_adj"] - out["ma20"]) / out["atr20"]
    out["ma_slope_atr"] = (out["ma20"] - out["ma20_lag"]) / out["atr20"]
    out["pullback_atr"] = (out["peak_close"] - out["close_adj"]) / out["atr20"]
    wt = cfg.w("trend")
    scale = p["trend_distance_scale_atr"]
    out["P"] = wt["ma_distance"] * (out["ma_distance_atr"] / scale).clip(-1, 1) + wt[
        "ma_slope"
    ] * out["ma_slope_atr"].clip(-1, 1)
    return out


# --- The module --------------------------------------------------------------------------------


def _ledger_rows(pack: DataPack, raw_close: pd.Series, cfg: ModuleConfig) -> pd.DataFrame:
    p = cfg.parameters
    nav = pack.account.nav_tradable
    rows = []
    for h in pack.holdings or []:
        if h.shares <= 0:
            continue  # receivable shares only: not tradable, not judged here
        notes = []
        if h.close_price is None:
            notes.append("no official close price")
        else:
            check = h.shares * h.close_price / nav
            if h.tradable_weight is None or abs(check - h.tradable_weight) > p["weight_tolerance"]:
                notes.append(f"official weight {h.tradable_weight} != {check:.6f}")
            tej = raw_close.get(h.code)
            if tej is None or pd.isna(tej) or abs(tej - h.close_price) > p["price_tolerance"]:
                notes.append(f"official close {h.close_price} != TEJ {tej}")
        weight = h.tradable_weight if h.tradable_weight is not None else np.nan
        cap = OFFICIAL_LIMITS.weight_cap(h.code)
        rows.append(
            {
                "code": h.code,
                "shares": h.shares,
                "receivable_shares": h.receivable_shares,
                "official_close_price": h.close_price,
                "tradable_weight": weight,
                "weight_cap": cap,
                "over_weight": bool(weight > cap + p["weight_tolerance"]),
                "ledger_note": "; ".join(notes),
            }
        )
    return pd.DataFrame(rows).set_index("code") if rows else pd.DataFrame()


def compute_hold(
    data: TejData,
    pool: ResearchPool,
    buy_signals: pd.DataFrame,
    cfg: ModuleConfig,
    pack: DataPack,
    previous: HoldState | None,
    *,
    as_of: date,
    trade_date: date,
    team_id: str,
) -> HoldResult:
    """Judge every tradable holding of the DataPack. buy_signals: the BUY run of the same day."""
    if pack.team_id != team_id or pack.trade_date != trade_date:
        raise HoldError(
            f"DataPack is for {pack.team_id} {pack.trade_date}, not {team_id} {trade_date}"
        )
    quality: dict[str, Any] = {
        "as_of": as_of.isoformat(),
        "trade_date": trade_date.isoformat(),
        "config_version": cfg.version,
        "config_sha256": cfg.sha256,
        "datapack_sha256": pack_sha256(pack),
        "data_snapshot": snapshot_id(data),
    }
    if "prev_settlement" in pack.missing or pack.holdings is None or pack.account is None:
        # Holdings unknown: nothing is judged healthy, the last valid state stays the base.
        quality["ledger"] = "UNKNOWN"
        kept = previous.positions if previous else {}
        state = HoldState(
            version=cfg.version, team_id=team_id, as_of_date=as_of, usable=False, positions=kept
        )
        return HoldResult(pd.DataFrame(), state, quality)
    if pack.as_of_date is not None and pack.as_of_date != as_of:
        raise HoldError(f"DataPack holdings are as of {pack.as_of_date}, the data is as of {as_of}")

    link, elapsed = continuity(
        previous, as_of=as_of, team_id=team_id, version=cfg.version, dates=data.dates
    )
    quality["state"] = link
    raw_close = data.panel("close_raw", until=as_of).iloc[-1]
    ledger = _ledger_rows(pack, raw_close, cfg)
    quality["receivable_only"] = [
        h.code for h in pack.holdings if h.shares <= 0 and h.receivable_shares > 0
    ]
    if ledger.empty:
        quality["ledger"] = "EMPTY"  # day 1, or genuinely no holdings
        state = HoldState(version=cfg.version, team_id=team_id, as_of_date=as_of)
        return HoldResult(pd.DataFrame(), state, quality)
    quality["ledger"] = "OK"

    codes = list(ledger.index)
    in_pool = [c for c in codes if c in pool.group_of and c in data.codes]
    trend = _trend(data, in_pool, as_of, cfg)
    shared = buy_signals.reindex(in_pool)[["H_tilde", "M", "F", "G", "rm20"]]
    s = ledger.join(trend).join(shared)
    wh = cfg.w("hold")
    s["G"] = s["G"].fillna(0)
    s["hold_score"] = (
        wh["momentum"] * s["M"] + wh["trend"] * s["P"] + wh["sector"] * s["H_tilde"]
        + wh["flow"] * s["F"] + wh["revenue"] * s["G"]
    )  # fmt: skip
    p = cfg.parameters
    price_known = s[["close_adj", "ma20", "atr20", "peak_close"]].notna().all(axis=1)
    s["hard_risk"] = price_known & (
        (s["close_adj"] < s["ma20"] - p["hard_ma_break_atr"] * s["atr20"])
        | ((s["pullback_atr"] >= p["hard_peak_pullback_atr"]) & (s["close_adj"] < s["ma20"]))
    )
    s["ready"] = (
        s[["P", "M", "F", "H_tilde", "rm20", "hold_score"]].notna().all(axis=1)
        & price_known
        & (s["ledger_note"] == "")
    )
    below = s["close_adj"] < s["ma20"]
    s["weak"] = s["ready"] & ((s["hold_score"] <= p["weak_score_max"]) | (below & (s["rm20"] <= 0)))
    s["healthy"] = (
        s["ready"]
        & (s["hold_score"] >= p["healthy_score_min"])
        & (s["close_adj"] >= s["ma20"] - p["healthy_ma_buffer_atr"] * s["atr20"])
        & ~s["weak"]
        & ~s["hard_risk"]
    )

    positions: dict[str, HoldPosition] = {}
    statuses, reasons = [], []
    known_days = link != "GAP"
    for code, row in s.iterrows():
        if code not in in_pool:
            statuses.append(REVIEW_UNIVERSE)
            reasons.append("holding outside the 106-stock pool")
            continue
        today = DaySignal(
            known=bool(row["ready"]) and known_days,
            healthy=bool(row["healthy"]),
            weak=bool(row["weak"]),
            hard_risk=bool(row["hard_risk"]),
        )
        prior = previous.positions.get(code) if previous and link != "FIRST" else None
        pos, status = step(prior, today, elapsed=elapsed, cfg=cfg)
        why = _reason(row, status, link)
        if row["over_weight"] and status in APPROVED:
            status = REVIEW_COMPLIANCE
        if row["over_weight"]:
            why = f"{why}; over the {row['weight_cap']:.0%} cap".lstrip("; ")
        pos.last_status = status
        positions[code] = pos
        statuses.append(status)
        reasons.append(why)
    s["status"] = statuses
    s["reason"] = reasons
    s["hold_approved"] = s["status"].isin(APPROVED)
    s["preserve_shares"] = s["hold_approved"]
    for name in ("episode_active", "episode_age", "recovery_streak", "risk_latched"):
        s[name] = [getattr(positions[c], name) if c in positions else None for c in s.index]

    state = HoldState(version=cfg.version, team_id=team_id, as_of_date=as_of, positions=positions)
    quality["holdings"] = len(s)
    quality["statuses"] = s["status"].value_counts().to_dict()
    return HoldResult(s, state, quality)


def _reason(row: pd.Series, status: str, link: Continuity) -> str:
    if row["hard_risk"]:
        return "hard risk: price broke well below its trend"
    if link == "GAP":
        return "STATE_GAP: days missing since the last state"
    if not row["ready"]:
        return row["ledger_note"] or "factor data incomplete"
    if status == HOLD:
        return "healthy" if row["healthy"] else "neutral after healthy"
    if status == HOLD_GRACE:
        return "pullback under observation"
    return "weak beyond the observation period or awaiting recovery"
