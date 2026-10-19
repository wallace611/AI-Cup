"""BUY module: AI / semiconductor sector rotation leaders (docs/spec/BUY-v2.0-EXCEL106.md) [code].

For the plan of trade date T, using data up to the last completed trading day t, it scores the
106-stock pool and marks buy candidates with a buy preference (summing to 1 over candidates):

    sector rotation H~ (§5)   residual momentum M (§6)   trend T (§7)   flows F (§8)
    revenue G (§9)            overheat penalty O (§10)
    L = 0.35 M + 0.25 T + 0.25 F + 0.15 G - 0.10 O_rank,   S = 0.40 H~ + 0.60 L
    candidate (SIGNAL_BUY) = Ready and GroupOK and LeaderOK and EntryOK (§11)
    buy_preference ~ exp(2 (S - S_max)) / max(sigma_20, sigma_floor) (§12)

All weights, windows and thresholds come from config/quant/buy_module_config.json.
Missing data never becomes zero: a stock without the data it needs is reported, not scored.
"""

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

import numpy as np
import pandas as pd

from dplan.quant.config import BuyConfig
from dplan.quant.data import TejData, finite, snapshot_id
from dplan.quant.pool import ResearchPool
from dplan.quant.rank import q_rank, shrunk_positive_q, shrunk_z, z_rank

Mode = Literal["SIGNAL_BUY", "INITIAL_BUILD"]


class BuyError(Exception):
    """The inputs cannot produce signals at all (e.g. no data for the requested day)."""


@dataclass
class BuyResult:
    signals: pd.DataFrame  # one row per pool stock, indexed by code
    quality: dict[str, Any] = field(default_factory=dict)

    @property
    def candidates(self) -> pd.DataFrame:
        return self.signals[self.signals["candidate"]]


# --- Inputs ------------------------------------------------------------------------------------


@dataclass
class _Frames:
    """Panels cut at t, restricted to the pool, plus daily log returns."""

    close: pd.DataFrame
    high: pd.DataFrame
    low: pd.DataFrame
    raw: pd.DataFrame
    amount: pd.DataFrame
    foreign: pd.DataFrame
    trust: pd.DataFrame
    returns: pd.DataFrame


def _frames(data: TejData, codes: list[str], as_of: date) -> _Frames:
    def cut(name: str) -> pd.DataFrame:
        return data.panel(name, until=as_of)[codes]

    close = cut("close_adj")
    close = close.where(close > 0)  # prices must be positive
    returns = finite(np.log(close / close.shift(1)))
    return _Frames(
        close=close,
        high=cut("high_adj"),
        low=cut("low_adj"),
        raw=cut("close_raw"),
        amount=cut("amount_twd"),
        foreign=cut("foreign_net_twd"),
        trust=cut("trust_net_twd"),
        returns=returns,
    )


def _complete(frame: pd.DataFrame, rows: int) -> pd.Series:
    """True for stocks whose last `rows` values are all present."""
    return frame.iloc[-rows:].notna().all() if len(frame) >= rows else frame.notna().all() & False


# --- Sector rotation H (§5) --------------------------------------------------------------------


def _sector(f: _Frames, groups: pd.Series, cfg: BuyConfig) -> tuple[pd.DataFrame, pd.Series, dict]:
    """Per group H, H~ and its parts; and the rotation sample flag per stock."""
    w = cfg.windows
    short, long_, base = w["short"], w["long"], w["heat_base"]
    span = short + base  # 25 days of returns and trading values
    sample = (
        _complete(f.returns, span)
        & _complete(f.amount, span)
        & _complete(f.foreign, short)
        & _complete(f.trust, short)
    )
    min_background = math.ceil(cfg.p("coverage") * len(groups))
    info = {"rotation_sample": int(sample.sum()), "rotation_min": min_background}
    columns = ["n", "rs20", "rs5", "acc5", "heat", "sector_flow", "breadth", "H", "H_tilde"]
    empty = pd.DataFrame(index=sorted(groups.unique()), columns=columns, dtype=float)
    if sample.sum() < min_background:
        info["sector_status"] = "BACKGROUND_TOO_SMALL"
        return empty, sample, info

    members = groups[sample[sample].index]
    size = groups.value_counts()
    count = members.value_counts().reindex(size.index, fill_value=0)
    valid = (count >= cfg.p("min_sector_members")) & (count >= cfg.p("coverage") * size)

    r = f.returns.iloc[-span:][members.index]
    a = f.amount.iloc[-span:][members.index]
    pool_r = r.mean(axis=1)
    rows = {}
    for g in size.index[valid.reindex(size.index)]:
        names = members[members == g].index
        excess = r[names].mean(axis=1) - pool_r
        share = a[names].sum(axis=1) / a.sum(axis=1)
        nb = f.foreign.iloc[-short:][names] + f.trust.iloc[-short:][names]
        ma = f.close.iloc[-long_:][names].mean()
        rows[g] = {
            "n": float(len(names)),
            "rs20": excess.iloc[-long_:].sum(),
            "rs5": excess.iloc[-short:].sum(),
            "acc5": excess.iloc[-short:].sum() - excess.iloc[-2 * short : -short].sum(),
            "heat": math.log(share.iloc[-short:].mean() / share.iloc[-span:-short].mean()),
            "sector_flow": nb.to_numpy().sum() / f.amount.iloc[-short:][names].to_numpy().sum(),
            "breadth": float((f.close.iloc[-1][names] > ma).mean()),
        }
    table = pd.DataFrame.from_dict(rows, orient="index", columns=columns[:-2]).astype(float)
    weights = cfg.w("sector")
    names = {
        "rs20": "rs20",
        "acc5": "acc5",
        "heat": "heat",
        "flow": "sector_flow",
        "breadth": "breadth",
    }
    table["H"] = sum(weights[k] * z_rank(table[col]) for k, col in names.items())
    shrink = cfg.p("shrinkage")
    table["H_tilde"] = table["n"] / (table["n"] + shrink) * table["H"]
    info["valid_groups"] = int(len(table))
    info["sector_status"] = "OK"
    return table.reindex(empty.index), sample, info


# --- Residual momentum M (§6) ------------------------------------------------------------------


def _residual_momentum(f: _Frames, groups: pd.Series, cfg: BuyConfig) -> tuple[pd.DataFrame, dict]:
    w = cfg.windows
    train, gap, min_train = w["train"], w["train_gap"], w["min_train"]
    span = train + gap
    r = f.returns.iloc[-span:]
    background = _complete(f.returns, span)
    info = {"model_background": int(background.sum())}
    result = pd.DataFrame(
        index=groups.index, columns=["rm20", "rm5", "momentum_train_n"], dtype=float
    )
    if background.sum() < math.ceil(cfg.p("coverage") * len(groups)) or len(r) < span:
        info["model_status"] = "BACKGROUND_TOO_SMALL"
        return result, info

    bg = r[background[background].index]
    bg_sum, bg_n = bg.sum(axis=1), int(background.sum())
    size = groups.value_counts()
    lam = cfg.p("ridge_alpha")
    for code in groups.index:
        g = groups[code]
        in_bg = bool(background.get(code, False))
        # Pool and group averages exclude the stock itself.
        m = (bg_sum - (r[code] if in_bg else 0)) / (bg_n - int(in_bg))
        others = [c for c in bg.columns if groups[c] == g and c != code]
        if len(others) < cfg.p("min_sector_others_momentum") or len(others) < cfg.p("coverage") * (
            size[g] - 1
        ):
            continue
        z = bg[others].mean(axis=1)
        y = r[code]
        tr, sig = slice(0, train), slice(train, span)
        if y.iloc[sig].isna().any():
            continue
        ok = y.iloc[tr].notna()
        if ok.sum() < min_train:
            continue
        mt, zt, yt = m.iloc[tr][ok].to_numpy(), z.iloc[tr][ok].to_numpy(), y.iloc[tr][ok].to_numpy()
        b, a = np.polyfit(mt, zt, 1)  # stage 1: group move net of the pool move
        ut = zt - a - b * mt
        sd_m, sd_u = mt.std(ddof=1), ut.std(ddof=1)
        if sd_m <= 0 or sd_u <= 0:
            continue
        mean_m, mean_u = mt.mean(), ut.mean()
        x = np.column_stack([(mt - mean_m) / sd_m, (ut - mean_u) / sd_u])
        alpha = yt.mean()  # x is centred on the training dates: the free intercept is the mean
        coef = np.linalg.solve(x.T @ x + lam * np.eye(2), x.T @ (yt - alpha))
        sigma = (yt - alpha - x @ coef).std(ddof=1)
        if not sigma > 0:
            continue
        ms, zs, ys = m.iloc[sig].to_numpy(), z.iloc[sig].to_numpy(), y.iloc[sig].to_numpy()
        xs = np.column_stack([(ms - mean_m) / sd_m, (zs - a - b * ms - mean_u) / sd_u])
        eps = ys - alpha - xs @ coef
        short = w["short"]
        result.loc[code] = [
            eps.sum() / (sigma * math.sqrt(gap)),
            eps[-short:].sum() / (sigma * math.sqrt(short)),
            float(ok.sum()),
        ]
    info["model_status"] = "OK"
    return result, info


# --- Trend, flows, revenue, overheat (§7-10) ---------------------------------------------------


def _stock_factors(f: _Frames, cfg: BuyConfig) -> pd.DataFrame:
    w = cfg.windows
    short, long_ = w["short"], w["long"]
    close, high, low = f.close, f.high, f.low
    prev = close.shift(1)
    true_range = (
        pd.concat([(high - low), (high - prev).abs(), (low - prev).abs()], keys=range(3))
        .groupby(level=1)
        .max()
    )
    true_range = true_range.reindex(close.index)
    atr = true_range.iloc[-long_:].mean().where(lambda s: s > 0)
    atr = atr.where(true_range.iloc[-long_:].notna().all())
    p = close.iloc[-1]
    ma5 = close.iloc[-short:].mean().where(close.iloc[-short:].notna().all())
    ma20 = close.iloc[-long_:].mean().where(close.iloc[-long_:].notna().all())
    prior_high = high.iloc[-long_ - 1 : -1].max().where(high.iloc[-long_ - 1 : -1].notna().all())
    r20, r5 = f.returns.iloc[-long_:], f.returns.iloc[-short:]
    a5 = f.amount.iloc[-short:]

    def ratio(num: pd.Series, den: pd.Series) -> pd.Series:
        return finite(num / den.where(den > 0))

    out = pd.DataFrame(
        {
            "close_adj": p,
            "ma5": ma5,
            "ma20": ma20,
            "atr20": atr,
            "breakout": (p - prior_high) / atr,
            "efficiency": ratio(r20.sum(), r20.abs().sum()).where(r20.notna().all()),
            "up_down_amount": ratio((a5 * np.sign(r5)).sum(), a5.sum()).where(
                a5.notna().all() & r5.notna().all()
            ),
            "flow_foreign": ratio(f.foreign.iloc[-short:].sum(), a5.sum()).where(
                f.foreign.iloc[-short:].notna().all() & a5.notna().all()
            ),
            "flow_trust": ratio(f.trust.iloc[-short:].sum(), a5.sum()).where(
                f.trust.iloc[-short:].notna().all() & a5.notna().all()
            ),
            "persistence": (
                np.sign(f.foreign.iloc[-short:]).mean() + np.sign(f.trust.iloc[-short:]).mean()
            ).where(f.foreign.iloc[-short:].notna().all() & f.trust.iloc[-short:].notna().all())
            / 2,
            "ma5_atr": (p - ma5) / atr,
            "volatility": r20.std(ddof=1).where(r20.notna().all()),
            "raw_close_asof": f.raw.iloc[-1],
            "amount_twd_asof": f.amount.iloc[-1],
        }
    )
    out["overheat"] = (out["ma5_atr"] - cfg.p("overheat_start")).clip(lower=0)
    return out


def _revenue(data: TejData, codes: list[str], as_of: date, trade_date: date) -> pd.DataFrame:
    rev = data.revenue_as_of(trade_date, as_of).reindex(codes)
    yoy1 = rev["rev1"] / rev["rev1_py"].where(rev["rev1_py"] > 0) - 1
    yoy3 = rev["rev3"] / rev["rev3_py"].where(rev["rev3_py"] > 0) - 1
    return pd.DataFrame(
        {
            "revenue_period": rev["period"],
            "revenue_published_date": rev["published_date"].dt.date,
            "yoy1": yoy1,
            "yoy3": yoy3,
            "revenue_growth_gap": yoy1 - yoy3,
        }
    )


# --- The module --------------------------------------------------------------------------------


def compute_buy(
    data: TejData,
    pool: ResearchPool,
    cfg: BuyConfig,
    *,
    as_of: date,
    trade_date: date,
    mode: Mode = "SIGNAL_BUY",
) -> BuyResult:
    """Score the pool at as_of (t) for trade_date (T). The caller picks the mode explicitly."""
    if trade_date <= as_of:
        raise BuyError(f"trade date {trade_date} must be after as_of {as_of}")
    if pd.Timestamp(as_of) not in data.dates:
        last = data.dates[data.dates <= pd.Timestamp(as_of)]
        latest = last[-1].date() if len(last) else None
        raise BuyError(f"TEJ data has no {as_of} (latest earlier day: {latest}); update the export")
    codes = [c for c in pool.codes if c in data.codes]
    groups = pool.groups().reindex(codes)
    f = _frames(data, codes, as_of)
    shrink = cfg.p("shrinkage")

    sector, rotation, sector_info = _sector(f, groups, cfg)
    momentum, model_info = _residual_momentum(f, groups, cfg)
    s = _stock_factors(f, cfg).join(momentum).join(_revenue(data, codes, as_of, trade_date))
    s.insert(0, "group_id", groups)
    s.insert(1, "name", [pool.names[c] for c in codes])
    s = s.join(
        sector[["rs20", "rs5", "acc5", "heat", "sector_flow", "breadth", "H", "H_tilde"]],
        on="group_id",
    )

    wm, wt, wf, wr = cfg.w("momentum"), cfg.w("trend"), cfg.w("flow"), cfg.w("revenue")
    s["M"] = wm["rm20"] * shrunk_z(s["rm20"], groups, shrink) + wm["rm5"] * shrunk_z(
        s["rm5"], groups, shrink
    )
    s["T"] = (
        wt["breakout"] * shrunk_z(s["breakout"], groups, shrink)
        + wt["efficiency"] * shrunk_z(s["efficiency"], groups, shrink)
        + wt["up_down_amount"] * shrunk_z(s["up_down_amount"], groups, shrink)
    )
    s["F"] = (
        wf["trust"] * shrunk_z(s["flow_trust"], groups, shrink)
        + wf["foreign"] * shrunk_z(s["flow_foreign"], groups, shrink)
        + wf["persistence"] * shrunk_z(s["persistence"], groups, shrink)
    )
    # Revenue: a missing part is ranked out, then neutral 0; the other part keeps its weight.
    s["G"] = wr["yoy3"] * shrunk_z(s["yoy3"], groups, shrink).fillna(0) + wr[
        "growth_gap"
    ] * shrunk_z(s["revenue_growth_gap"], groups, shrink).fillna(0)
    s["overheat_penalty_score"] = shrunk_positive_q(s["overheat"], groups, shrink)
    ws = cfg.w("stock")
    s["L"] = (
        ws["momentum"] * s["M"]
        + ws["trend"] * s["T"]
        + ws["flow"] * s["F"]
        + ws["revenue"] * s["G"]
        - cfg.w("overheat_penalty") * s["overheat_penalty_score"]
    )
    wtot = cfg.w("total")
    s["S"] = wtot["sector"] * s["H_tilde"] + wtot["stock"] * s["L"]

    # Ready: everything the score needs is present (§11).
    core = [
        "close_adj", "atr20", "breakout", "efficiency", "up_down_amount", "flow_foreign",
        "flow_trust", "persistence", "ma5_atr", "rm20", "rm5", "H_tilde", "M", "T", "F", "L", "S",
    ]  # fmt: skip
    raw_ok = s["raw_close_asof"] > 0
    s["eligible"] = rotation.reindex(codes).fillna(False) & raw_ok & s[core].notna().all(axis=1)

    valid_groups = sector["H_tilde"].dropna()
    s["sector_percentile"] = s["group_id"].map(q_rank(valid_groups))
    s["stock_percentile"] = q_rank(s["L"].where(s["eligible"]))
    p = cfg.parameters
    s["group_ok"] = (
        (len(valid_groups) > 1)
        & (s["sector_percentile"] >= p["sector_percentile_min"])
        & (s["rs5"] > 0)
        & (s["breadth"] > p["breadth_min_exclusive"])
    )
    s["leader_ok"] = (
        (s["stock_percentile"] >= p["stock_percentile_min"])
        & (s["rm20"] > 0)
        & (s["close_adj"] > s["ma20"])
    )
    s["entry_ok"] = (
        (s["breakout"] >= p["breakout_min"])
        & (s["breakout"] <= p["breakout_max"])
        & (s["up_down_amount"] > 0)
        & (s["ma5_atr"] <= p["ma5_atr_max"])
    )
    if mode == "SIGNAL_BUY":
        s["candidate"] = s["eligible"] & s["group_ok"] & s["leader_ok"] & s["entry_ok"]
    else:
        s["candidate"] = s["eligible"].copy()
    s["score_rank"] = s["S"].where(s["eligible"]).rank(ascending=False, method="min")

    # Buy preference among candidates (§12).
    vol = s["volatility"]
    positive = vol[(vol > 0) & s.index.isin(codes)]
    floor = positive.quantile(p["volatility_floor_quantile"]) if len(positive) else np.nan
    cand = s[s["candidate"]]
    s["buy_preference"] = 0.0
    if len(cand):
        top = cand["S"].max()
        a = np.exp(p["score_temperature"] * (cand["S"] - top)) / np.maximum(
            cand["volatility"], floor
        )
        s.loc[cand.index, "buy_preference"] = a / a.sum()

    s["status"], s["reason"] = zip(*(_explain(row, mode) for _, row in s.iterrows()), strict=True)
    s["revenue_note"] = np.where(
        s["yoy3"].isna() & s["revenue_growth_gap"].isna(), "G=0: no revenue", ""
    )
    quality = {
        "as_of": as_of.isoformat(),
        "trade_date": trade_date.isoformat(),
        "mode": mode,
        "config_version": cfg.version,
        "config_sha256": cfg.sha256,
        "data_snapshot": snapshot_id(data),
        "pool_size": len(codes),
        **sector_info,
        **model_info,
        "eligible": int(s["eligible"].sum()),
        "candidates": int(s["candidate"].sum()),
        "volatility_floor": None if pd.isna(floor) else float(floor),
    }
    return BuyResult(signals=s, quality=quality)


def _explain(row: pd.Series, mode: Mode) -> tuple[str, str]:
    if not row["eligible"]:
        missing = []
        if not row["raw_close_asof"] > 0:
            missing.append("no raw close at t")
        if pd.isna(row["H_tilde"]):
            missing.append("sector not valid")
        if pd.isna(row["rm20"]):
            missing.append("residual model not valid")
        if pd.isna(row["atr20"]) or pd.isna(row["breakout"]):
            missing.append("price history")
        if pd.isna(row["F"]):
            missing.append("flows")
        return "NOT_READY", "; ".join(missing) or "core data incomplete"
    if row["candidate"]:
        return "CANDIDATE", mode
    failed = [n for n in ("group_ok", "leader_ok", "entry_ok") if not row[n]]
    return "NO_SIGNAL", "failed " + ", ".join(failed)
