"""The reasoning stage: the quant plan written out as the D-Plan's layers [code].

    build_reasoning(plan, context, quotes, ...) -> Reasoning   (runs/<T>/reasoning.json)

Everything comes from templates filled with the plan's numbers: no LLM, so the same plan always
gives the same text, and every number in a statement is a number the models computed.

    sources        what the numbers were read from: the TEJ exports (vendor) and the T-1 quotes
                   of TWSE / TPEx (the prices the order formula uses)
    observations   facts only: two market facts (pool breadth, leading groups) and one per stock
                   held or traded (returns, distance to the 20-day average, flows, revenue)
    market_view    posture from the plan (intent from the net exposure, cash range around the
                   estimated cash after the orders); regime by rule; stance follows the intent
    inferences     one per stock: why the models buy, add, trim, sell or keep it
    decisions      one per plan row; every other holding is a no_trade decision
    orders         the official formula (dplan.orders), checked by the ConstraintChecker

funding_for is set only on an opportunity swap's sell, and only when removing that sell would
leave cash below the declared floor (the rule's definition of a funding gap). Risk exits and
trims are signal-driven sells and never carry it.

With the review stage (dplan.review), the market view's text and each reviewed stock's
inference come from the LLM (`written`), citing the same observations; the posture, the
decisions and the orders still come from code. Stocks without a written inference (for example
a replacement picked after the review skipped a buy) keep the template.

Internal ids never clash with the teammates' ids (S9xx, O501-O502 market facts, O600-O749 one per
universe stock by its place in the sorted 150, I5xx, D5xx); the assembler renumbers everything.
"""

import math
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict

from dplan.constraints import ConstraintResult, check_constraints
from dplan.core.active_share import EtfHoldings
from dplan.core.limits import INTERNAL_LIMITS
from dplan.core.simulate import simulate
from dplan.market_data import TAIPEI, DailyQuotes
from dplan.models import (
    Decision,
    Inference,
    MarketView,
    NoTradeDecision,
    Observation,
    PortfolioContext,
    Posture,
    Universe,
)
from dplan.models.dplan import Regime, Stance
from dplan.orders import generate_orders
from dplan.quant.data import ADJUSTED, INSTITUTIONAL, REVENUE, UNADJUSTED
from dplan.quant.day import PlanRow, QuantPlan, StockFacts

STRATEGY = "主動 AI 供應鏈瓶頸動能"
TEJ_URL = "https://www.tej.com.tw/"
CASH_MARGIN = 0.03  # the declared cash range: estimated cash after the orders +- 3 points
REGIME_ON, REGIME_OFF = 0.60, 0.40  # share of the pool above its 20-day average

SRC = {ADJUSTED: "S901", UNADJUSTED: "S902", INSTITUTIONAL: "S903", REVENUE: "S904"}
SRC_EXCHANGE = {"twse": "S905", "tpex": "S906"}
OBS_BREADTH, OBS_GROUPS = "O501", "O502"


class WrittenInference(BaseModel):
    """An inference written by the review stage for one stock."""

    model_config = ConfigDict(extra="forbid")

    premise_refs: list[str]
    logic: str
    counter_evidence: str | None
    conclusion: str


class WrittenView(BaseModel):
    """The market view's text written by the review stage; the posture stays with code."""

    model_config = ConfigDict(extra="forbid")

    basis_refs: list[str]
    regime: Regime
    stance: Stance
    logic: str
    counter_evidence: str | None


class Written(BaseModel):
    market: WrittenView
    stocks: dict[str, WrittenInference]


class Reasoning(BaseModel):
    """runs/<T>/reasoning.json: everything the assembler needs besides the metadata."""

    model_config = ConfigDict(extra="forbid")

    sources: list[dict[str, Any]]
    observations: list[Observation]
    market_view: MarketView
    inferences: list[Inference]
    constraints: ConstraintResult  # decisions, no_trade, orders and the ConstraintChecker report


# --- Sources and observations ------------------------------------------------------------------


def _at(day: Any, time: str = "13:30:00") -> str:
    return f"{day}T{time}+08:00"


def build_sources(plan: QuantPlan, quotes: DailyQuotes) -> list[dict[str, Any]]:
    sources = []
    for tej in plan.tej_files:
        as_of = (
            _at(plan.revenue_published, "00:00:00") if tej.dataset == REVENUE else _at(plan.as_of)
        )
        if tej.dataset == REVENUE and plan.revenue_published is None:
            continue
        sources.append({
            "source_id": SRC[tej.dataset], "authority": "vendor", "url": TEJ_URL,
            "name": f"TEJ {tej.dataset}（{tej.files} 個匯出檔，sha256 {tej.sha256[:12]}）",
            "content_as_of": as_of,
        })  # fmt: skip
    return sources + exchange_sources(quotes)


def exchange_sources(
    quotes: DailyQuotes, ids: Mapping[str, str] = SRC_EXCHANGE
) -> list[dict[str, Any]]:
    """The T-1 closing quotes of TWSE and TPEx as official-format sources."""
    fetched = quotes.fetched_at.astimezone(TAIPEI).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    sources = []
    for market, sid in ids.items():
        host = "twse.com.tw" if market == "twse" else "tpex.org.tw"
        urls = [u for u in quotes.urls if host in u]
        if urls:
            sources.append({
                "source_id": sid, "authority": market, "url": urls[0],
                "name": f"{'證交所' if market == 'twse' else '櫃買中心'} {quotes.date} 收盤行情",
                "content_as_of": _at(quotes.date), "fetched_at": fetched,
            })  # fmt: skip
    return sources


def stock_obs_id(code: str, universe: Universe) -> str:
    """The fixed observation id of a stock's facts: O600 + its place in the sorted universe."""
    return f"O{600 + sorted(universe.tickers).index(code)}"


def quant_observations(plan: QuantPlan, universe: Universe) -> list[Observation]:
    """The market facts and the facts of every stock in the plan."""
    return market_observations(plan) + [
        stock_observation(stock_obs_id(c, universe), s, universe.get(c).market, plan)
        for c, s in sorted(plan.stocks.items())
    ]


def market_observations(plan: QuantPlan) -> list[Observation]:
    m = plan.market
    pct = 100 * m.above_ma20 / m.pool_size
    groups = "、".join(
        f"{g.name}（分數 {g.score:+.2f}，近 20 日相對研究池 {g.rs20_pct:+.1f}%）"
        for g in m.top_groups
    )
    return [
        Observation(
            obs_id=OBS_BREADTH, source_ref=[SRC[ADJUSTED]], topic="pool_breadth",
            statement=(
                f"{plan.as_of} 收盤，研究池 {m.pool_size} 檔中 {m.above_ma20} 檔"
                f"（{pct:.0f}%）收在 20 日均線之上，近 20 日報酬中位數 {m.median_ret20_pct:+.2f}%"
            ),
            values={"above_ma20_pct": round(pct, 2), "median_ret20_pct": m.median_ret20_pct},
        ),
        Observation(
            obs_id=OBS_GROUPS, source_ref=[SRC[ADJUSTED], SRC[UNADJUSTED], SRC[INSTITUTIONAL]],
            topic="sector_rotation",
            statement=f"族群輪動分數前三：{groups}",
            values={
                f"group{i}_{k}": v
                for i, g in enumerate(m.top_groups, 1)
                for k, v in (("score", g.score), ("rs20_pct", g.rs20_pct))
            },
        ),
    ]  # fmt: skip


def _period(raw: str) -> str:
    """'202608' (TEJ's 年月) as '2026 年 8 月'."""
    digits = raw.split(".")[0]
    return f"{digits[:4]} 年 {int(digits[4:])} 月" if len(digits) == 6 else "最新月份"


def stock_observation(obs_id: str, s: StockFacts, market: str, plan: QuantPlan) -> Observation:
    f = s.facts
    parts = [f"{s.code} {s.name}（{s.group}）前日收盤 {s.close:g} 元"]
    if "ret20_pct" in f:
        parts.append(f"近 20 日報酬 {f['ret20_pct']:+.1f}%")
    if "ma_distance_atr" in f:
        parts.append(f"收盤距 20 日均線 {f['ma_distance_atr']:+.2f} ATR")
    if "pullback_atr" in f:
        parts.append(f"自 20 日高點回落 {f['pullback_atr']:.2f} ATR")
    if "foreign_5d_pct" in f and "trust_5d_pct" in f:
        parts.append(
            f"外資、投信近 5 日淨買超占成交值 {f['foreign_5d_pct']:+.1f}%、"
            f"{f['trust_5d_pct']:+.1f}%"
        )
    revenue = "revenue_yoy_pct" in f and plan.revenue_published is not None
    if revenue:
        parts.append(
            f"{_period(s.notes.get('revenue_period', ''))}營收年增 {f['revenue_yoy_pct']:+.1f}%"
        )
    if "weight_pct" in f:
        parts.append(f"占可交易淨值 {f['weight_pct']:.2f}%")
    refs = [SRC_EXCHANGE[market], SRC[ADJUSTED]]
    if "foreign_5d_pct" in f:
        refs.append(SRC[INSTITUTIONAL])
    if revenue:
        refs.append(SRC[REVENUE])
    return Observation(
        obs_id=obs_id, source_ref=refs, topic="stock_facts",
        statement="；".join(parts), values={"close": s.close, **f},
    )  # fmt: skip


# --- Inferences --------------------------------------------------------------------------------


def _rank(s: StockFacts) -> str:
    sc = s.scores
    if "S" not in sc:
        return "總分不足以計算"
    rank = f"，研究池第 {int(sc['rank'])} 名" if "rank" in sc else ""
    return f"量化總分 S={sc['S']:+.2f}{rank}"


def inference_text(
    s: StockFacts, row: PlanRow | None, plan: QuantPlan
) -> tuple[str, str, str | None]:
    """(logic, conclusion, counter_evidence) for one stock."""
    sc, f, st, notes = s.scores, s.facts, s.statuses, s.notes
    name = f"{s.code} {s.name}"
    h = (
        f"族群「{s.group}」輪動分數 {sc['H_tilde']:+.2f}"
        if "H_tilde" in sc
        else f"族群「{s.group}」"
    )
    if row is None:
        return _keep_text(s, plan)
    w = f"目標權重 {row.target_weight:.2%}（{row.target_shares:,} 股）"

    if row.origin == "INITIAL_BUILD":
        return (
            f"首日全現金建倉。{name} {_rank(s)}；{h}。依「{STRATEGY}」策略，以族群輪動、個股殘差"
            f"動能、趨勢、籌碼與營收綜合評分，按波動調整後的買進偏好配置{w}。",
            f"首日建倉，{w}",
            "首日建倉不要求突破條件；若之後跌破 20 日均線並持續轉弱，由續抱與減碼規則處理",
        )
    if row.origin == "REPLACEMENT_OR_CASH_ALLOCATION":
        verb = "新建倉" if row.action == "BUY" else "加碼"
        extra = []
        if "rm20" in sc:
            extra.append(f"20 日殘差動能 {sc['rm20']:+.2f}")
        if "breakout_atr" in sc:
            extra.append(f"較前 20 日高點 {sc['breakout_atr']:+.2f} ATR")
        return (
            f"{name} 通過每日買進條件（族群輪動居前、個股領先、站上 20 日均線並突破前高、"
            f"追價未過熱）：{h}，{'、'.join(extra) or '動能資料齊全'}；{_rank(s)}。符合"
            f"「{STRATEGY}」辨識強勢瓶頸環節的原則，依買進偏好{verb}至{w}。",
            f"{verb}，{w}",
            "若跌破 20 日均線且殘差動能轉負，將進入續抱觀察期",
        )
    if row.origin == "COMPLIANCE_FILL":
        verb = "新建倉" if row.action == "BUY" else "加碼"
        return (
            f"今日買進訊號不足以維持持股 20–30 檔且現金不超過 24% 的配置，自資料完整的研究池股票中"
            f"依總分由高到低補入：{name} {_rank(s)}，{verb}至{w}。此筆是為符合組合規定的配置，"
            "不是進場訊號。",
            f"合規配置{verb}，{w}",
            "非訊號買進；之後出現訊號候選或本股轉弱時優先汰換",
        )
    if row.origin in ("OPPORTUNITY_IN", "OPPORTUNITY_OUT") and plan.opportunity:
        o = plan.opportunity
        if row.origin == "OPPORTUNITY_IN":
            return (
                f"機會換股換入：{name} {_rank(s)}，總分百分位較換出的 {o.old} 高 {o.delta_q:.2f}"
                f"（門檻 0.25），同一組配對已連續 {o.streak} 個交易日成立；換手成本率 0.785% 低於"
                f"上限 1%，新建倉{w}。",
                f"換入 {o.old}，{w}",
                "若換入後跌破 20 日均線，依續抱規則觀察",
            )
        return (
            f"機會換股換出：{name} 仍可續抱，但總分百分位落後換入的 {o.new} {o.delta_q:.2f}"
            f"（門檻 0.25），連續 {o.streak} 個交易日確認，且已持有超過 5 個交易日；"
            f"全數賣出 {row.shares:,} 股，資金轉入 {o.new}。",
            f"換出至 {o.new}",
            None,
        )
    if row.origin == "RISK_TRIM":
        if notes.get("trim") == "over the cap":
            cap = sc.get("weight_cap", 0.10)
            return (
                f"{name} 權重 {f.get('weight_pct', 0):.2f}% 超過單檔上限 {cap:.0%}，依規定減碼至"
                f"上限減 0.5 個百分點以內，{w}。",
                f"超限減碼，{w}",
                None,
            )
        level = int(sc.get("trim_level", 0))
        d = f"減碼嚴重度 D={sc['D']:.2f}，" if "D" in sc else ""
        return (
            f"{name} 續抱狀態轉為風險觀察（{_hold_note(s)}）：{d}累計減碼第 {level} 級"
            f"（25%／50%／75%，以事件開始時的股數為基準），減至{w}。",
            f"第 {level} 級減碼，{w}",
            "連續 2 個健康交易日即結束本次減碼事件，不再續減",
        )
    if row.origin == "RISK_EXIT":
        trigger = st.get("trigger", "")
        if "HARD_RISK" in trigger:
            why = (
                f"觸發硬風險（收盤距 20 日均線 {f.get('ma_distance_atr', float('nan')):+.2f} ATR、"
                f"自 20 日高點回落 {f.get('pullback_atr', float('nan')):.2f} ATR；"
                "條件為跌破均線 2 ATR，"
                "或高點回落 3 ATR 且在均線之下）"
            )
        elif "SEVERE" in trigger:
            why = (
                "連續 2 個交易日嚴重弱化（減碼嚴重度 D≥0.60、殘差動能為負、跌破 20 日均線，"
                "族群或法人同步轉弱）"
            )
        else:
            why = "最高級減碼完成後，仍連續 2 個交易日動能為負、收在均線下且續抱分數低於 0.05"
        return (
            f"{name} {why}，依賣出規則建立出清意圖，全數賣出 {row.shares:,} 股。",
            "全數出清",
            "出清意圖成立後，只有連續 2 個健康交易日才會取消",
        )
    act = ACTION_ZH[row.action]
    return (f"{name} 依量化計畫{act}，{w}。", f"{act}，{w}", None)


# The modules' reasons are English; the D-Plan text is Chinese. Unknown reasons are left out.
HOLD_REASON_ZH = {
    "healthy": "趨勢健康",
    "neutral after healthy": "健康後轉為中性",
    "pullback under observation": "拉回觀察中",
    "weak beyond the observation period or awaiting recovery": "觀察期後仍偏弱或等待恢復",
    "hard risk": "價格明顯跌破趨勢",
    "STATE_GAP": "觀察紀錄有斷檔",
    "factor data incomplete": "因子資料不完整",
}
HOLD_STATUS_ZH = {
    "HOLD": "續抱", "HOLD_GRACE": "拉回觀察", "REVIEW_RISK": "風險觀察",
    "REVIEW_COMPLIANCE": "超過權重上限", "REVIEW_UNIVERSE": "不在研究池內", "UNKNOWN": "資料不足",
}  # fmt: skip
TRIM_STATUS_ZH = {
    "TARGET_REACHED": "本次減碼目標已達成", "NO_LOT_REDUCTION": "減碼量不足一張",
    "ODD_LOT_REVIEW": "持股含零股，無法部分減碼", "REVIEW_SMALL_POSITION": "部位過小，無法再減",
    "REVIEW_POSITION_CHANGE": "減碼期間持股增加，暫停確認", "NO_TRIM": "未達減碼條件",
    "UNKNOWN": "資料不足",
}  # fmt: skip
SELL_BLOCKED_ZH = {
    "ODD_LOT_SELL_ALL_CONFLICT": "持股含零股，無法以整張全數賣出",
    "REVIEW_POSITION_CHANGE": "出清意圖期間持股增加，暫停一日確認",
    "UNKNOWN": "帳本或價格資料無法確認",
}


def _hold_note(s: StockFacts) -> str:
    k = f"續抱分數 K={s.scores['K']:+.2f}" if "K" in s.scores else "續抱分數不足"
    reason = s.notes.get("hold", "")
    zh = next((v for key, v in HOLD_REASON_ZH.items() if reason.startswith(key)), "")
    return f"{k}，{zh}" if zh else k


def _keep_text(s: StockFacts, plan: QuantPlan) -> tuple[str, str, str | None]:
    name, hold, sell = f"{s.code} {s.name}", s.statuses.get("hold", ""), s.statuses.get("sell", "")
    blocked_exit = sell in ("ODD_LOT_SELL_ALL_CONFLICT", "REVIEW_POSITION_CHANGE") or (
        sell == "UNKNOWN" and s.notes.get("sell", "").startswith("exit intent kept")
    )
    if blocked_exit:
        return (
            f"{name} 已有出清意圖，但今日無法產生合法委託（{SELL_BLOCKED_ZH[sell]}），"
            "暫不交易，下一交易日以最新庫存重新處理。",
            "出清意圖保留，今日不交易",
            None,
        )
    if hold == "HOLD":
        k = f"續抱分數 K={s.scores['K']:+.2f}" if "K" in s.scores else "續抱分數不足"
        return (f"{name} 續抱：{k}，趨勢健康，今日不調整。", "續抱", None)
    if hold == "HOLD_GRACE":
        day = int(s.scores.get("grace_day", 1))
        return (
            f"{name} 拉回觀察第 {day} 日（最多 3 個交易日）：{_hold_note(s)}；觀察期內維持持股。",
            "拉回觀察，續抱",
            "觀察期滿仍未恢復健康，將轉入減碼評估",
        )
    if hold == "REVIEW_RISK":
        return (
            f"{name} 風險觀察中（{_hold_note(s)}），本次減碼已到位或無法以整張再減"
            f"（{TRIM_STATUS_ZH.get(s.statuses.get('trim', ''), '無減碼判斷')}），今日不調整。",
            "風險觀察，暫不調整",
            "連續 2 個健康交易日將結束風險觀察",
        )
    return (
        f"{name} 今日不調整（續抱判斷：{HOLD_STATUS_ZH.get(hold, '無')}，{_hold_note(s)}）。",
        "今日不調整",
        None,
    )


# --- market_view -------------------------------------------------------------------------------


def regime(plan: QuantPlan) -> str:
    m = plan.market
    share = m.above_ma20 / m.pool_size
    if share >= REGIME_ON and m.median_ret20_pct > 0:
        return "risk_on"
    if share <= REGIME_OFF and m.median_ret20_pct < 0:
        return "risk_off"
    return "neutral"


STANCE = {"increase": "aggressive", "hold": "neutral", "reduce": "defensive"}
REGIME_ZH = {"risk_on": "風險偏好", "neutral": "中性震盪", "risk_off": "風險趨避"}
COUNTER = {
    "risk_on": "若研究池收在 20 日均線之上的比例跌破 40% 且 20 日報酬中位數轉負，將轉為風險趨避",
    "neutral": "比例回升至 60% 以上且中位數為正則轉為風險偏好；跌破 40% 且中位數為負則轉為風險趨避",
    "risk_off": "若研究池收在 20 日均線之上的比例回升至 60% 以上且中位數轉正，將轉為風險偏好",
}
ACTION_ZH = {"BUY": "新建倉", "ADD": "加碼", "TRIM": "減碼", "SELL_ALL": "出清"}


def cash_range(cash: float) -> tuple[float, float]:
    low = max(INTERNAL_LIMITS.min_cash_pct, math.floor((cash - CASH_MARGIN) * 1e4) / 1e4)
    high = min(INTERNAL_LIMITS.max_cash_pct, math.ceil((cash + CASH_MARGIN) * 1e4) / 1e4)
    return min(low, max(0.0, math.floor(cash * 1e4) / 1e4)), max(high, low)


def market_view(plan: QuantPlan, posture: Posture, cash: float, net_buy: float) -> MarketView:
    m, r = plan.market, regime(plan)
    counts: dict[str, int] = {}
    for row in plan.rows:
        counts[row.action] = counts.get(row.action, 0) + 1
    if plan.mode == "INITIAL_BUILD":
        today = f"首日全現金建倉 {len(plan.rows)} 檔"
    elif counts:
        today = "、".join(f"{ACTION_ZH[a]} {n} 檔" for a, n in counts.items())
    else:
        today = "持股全部續抱，不交易"
    pct = 100 * m.above_ma20 / m.pool_size
    logic = (
        f"研究池 {m.pool_size} 檔中 {pct:.0f}% 收在 20 日均線之上，近 20 日報酬中位數 "
        f"{m.median_ret20_pct:+.2f}%，判定為{REGIME_ZH[r]}；族群輪動以「"
        f"{m.top_groups[0].name if m.top_groups else '—'}」最強。今日依「{STRATEGY}」"
        f"的量化模型：{today}；淨買超 {net_buy:+.2%} 淨值，委託後預估現金 {cash:.2%}。"
    )
    return MarketView(
        basis_refs=[OBS_BREADTH, OBS_GROUPS],
        logic=logic,
        regime=r,
        stance=STANCE[posture.net_exposure_intent],
        posture=posture,
        counter_evidence=COUNTER[r],
    )


# --- The stage ---------------------------------------------------------------------------------


def build_reasoning(
    plan: QuantPlan,
    context: PortfolioContext,
    quotes: DailyQuotes,
    universe: Universe,
    *,
    benchmarks: Sequence[EtfHoldings],
    drift_days: Mapping[str, int] | None = None,
    written: Written | None = None,
    news_observations: Sequence[Observation] = (),
    news_sources: Sequence[dict[str, Any]] = (),
) -> Reasoning:
    """The D-Plan's layers for the plan, with orders, checked by the ConstraintChecker.

    `written`: the review stage's texts; `news_*`: the news facts it may cite, with their
    sources. The result may fail the check (`reasoning.constraints.passed`); the pipeline stops
    then.
    """
    rows = {r.code: r for r in plan.rows}
    observations = quant_observations(plan, universe) + list(news_observations)
    inferences, decisions, no_trade = [], [], []
    decision_of: dict[str, str] = {}
    held_or_traded = {*plan.holdings, *rows}
    for i, (code, s) in enumerate(sorted(plan.stocks.items()), start=1):
        if code not in held_or_traded:
            continue  # facts of a stock the review dropped: kept only for citations
        obs_id, inf_id = stock_obs_id(code, universe), f"I{500 + i}"
        mine = written.stocks.get(code) if written else None
        if mine is not None:
            logic, conclusion, counter = mine.logic, mine.conclusion, mine.counter_evidence
            premises = mine.premise_refs
        else:
            logic, conclusion, counter = inference_text(s, rows.get(code), plan)
            premises = [obs_id, OBS_BREADTH]
        inferences.append(
            Inference(
                inf_id=inf_id, premise_refs=premises, logic=logic,
                counter_evidence=counter, conclusion=conclusion,
            )
        )  # fmt: skip
        row = rows.get(code)
        if row is None:
            no_trade.append(NoTradeDecision(ticker=code, reason_refs=[inf_id], reason=conclusion))
        else:
            decision_of[code] = f"D{500 + len(decisions) + 1}"
            decisions.append(
                Decision(
                    decision_id=decision_of[code], ticker=code, action=row.action,
                    target_weight=row.target_weight, inference_refs=[inf_id],
                )
            )  # fmt: skip

    # Posture from the orders the formula gives, priced as the ConstraintChecker prices them.
    orders = generate_orders(decisions, context)
    sim = simulate(context, orders, include_fees=True)
    posture = Posture(
        net_exposure_intent=plan.intent, target_cash_pct_range=cash_range(sim.cash_pct)
    )
    decisions = _with_funding(decisions, plan, decision_of, context, posture)
    constraints = check_constraints(
        posture, decisions, no_trade, context=context, universe=universe,
        inference_ids={i.inf_id for i in inferences}, benchmarks=benchmarks,
        drift_days=drift_days,
    )  # fmt: skip
    view = market_view(plan, posture, sim.cash_pct, sim.net_buy / context.prev_nav)
    if written is not None:
        w = written.market
        view = MarketView(
            basis_refs=w.basis_refs, logic=w.logic, regime=w.regime, stance=w.stance,
            posture=posture, counter_evidence=w.counter_evidence,
        )  # fmt: skip
    return Reasoning(
        sources=build_sources(plan, quotes) + list(news_sources),
        observations=observations,
        market_view=view,
        inferences=inferences,
        constraints=constraints,
    )


def _with_funding(
    decisions: list[Decision],
    plan: QuantPlan,
    decision_of: dict[str, str],
    context: PortfolioContext,
    posture: Posture,
) -> list[Decision]:
    """Mark the opportunity sell as funding the opportunity buy, if the gap is real."""
    if plan.opportunity is None:
        return decisions
    old, new = decision_of.get(plan.opportunity.old), decision_of.get(plan.opportunity.new)
    if old is None or new is None:
        return decisions
    without = [d for d in decisions if d.decision_id != old]
    cash = simulate(context, generate_orders(without, context), include_fees=True).cash_pct
    if cash >= posture.target_cash_pct_range[0]:
        return decisions  # no funding gap: the buy fits without this sell
    return [
        d.model_copy(update={"funding_for": [new]}) if d.decision_id == old else d
        for d in decisions
    ]
