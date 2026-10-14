"""Walk through one trading day of the D-Plan pipeline, printing what each stage produces.

The LLM stages are hand-written stand-ins (the real modules come in steps 5-6); everything from
OrderGeneration on uses the real code where it exists. Run with:

    conda activate ai-cup
    python scripts/demo_models.py

Outputs go to runs/demo/: the D-Plan and the portfolio context, so you can re-run the
Validator by hand:

    python -m dplan.validator runs/demo/D-Plan_*.json --context runs/demo/context_2026-10-27.json
"""

import copy
import math
import sys
from collections.abc import Callable
from datetime import date
from typing import Any

from dplan.core.simulate import simulate
from dplan.models import (
    AgentMetadata,
    Decision,
    DPlan,
    Inference,
    MarketView,
    NoTradeDecision,
    Observation,
    Order,
    PortfolioContext,
    Posture,
    dump_dplan,
    load_dplan,
    load_universe,
    write_dplan,
)
from dplan.paths import REPO_ROOT
from dplan.validator import validate

# Windows consoles may not encode every character; never crash on printing.
sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]

OUT_DIR = REPO_ROOT / "runs" / "demo"
TRADE_DATE = date(2026, 10, 27)


def stage(title: str) -> None:
    print(f"\n=== {title} " + "=" * max(0, 74 - len(title)))


def pct(value: float) -> str:
    return f"{value:.2%}"


# =============================================================================================
# INPUTS
# =============================================================================================

# --- Input 1: SystemStatus from the ledger (settled after T-1 close) -------------------------
# A compliant 22-stock portfolio. Prices other than 2330 are a flat 100 NTD for readability.
universe = load_universe()
ai_stocks = sorted(s.ticker for s in universe.stocks if s.ai_chain and s.ticker != "2330")
HELD_OTHERS = ai_stocks[:21]  # 21 AI supply-chain stocks, 3.4% each
NEW_STOCK = ai_stocks[21]  # an AI stock we do not hold yet

context = PortfolioContext(
    trade_date=TRADE_DATE,
    prev_nav=1_000_000_000,
    cash=49_200_000,
    holdings={"2330": 160_000, **{t: 340_000 for t in HELD_OTHERS}},
    prev_close={"2330": 1480.0, **{t: 100.0 for t in [*HELD_OTHERS, NEW_STOCK]}},
)

# --- Input 2: sources.json from the separate SourceModule system (opaque dicts) -------------
sources = [
    {
        "source_id": "S1",
        "authority": "twse",
        "url": "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
        "content_as_of": "2026-10-26T18:30:00+08:00",
    },
    {
        "source_id": "S2",
        "authority": "vendor",
        "url": "https://finance.example.com/us-close/2026-10-26",
        "content_as_of": "2026-10-27T04:00:00+08:00",
    },
]

stage("[0] Inputs")
print(f"portfolio : NAV {context.prev_nav:,} | cash {context.cash:,} "
      f"({pct(context.cash / context.prev_nav)}) | {len(context.holdings)} holdings")  # fmt: skip
print(f"            2330: {context.holdings['2330']:,} sh x 1480 = "
      f"{pct(context.holdings['2330'] * 1480 / context.prev_nav)} of NAV")  # fmt: skip
print(f"sources   : {len(sources)} entries from the SourceModule (passed through untouched)")

# =============================================================================================
# [LLM] STAGES (hand-written stand-ins)
# =============================================================================================

# --- ObservationModule: facts only, every number traceable to a source ----------------------
observations = [
    Observation(
        obs_id="O1",
        source_ref=["S1"],
        topic="tw_market",
        statement=f"TAIEX 收 23,412.5（-0.62%）；{NEW_STOCK} 近 5 日成交量放大 2.1 倍",
        values={"TAIEX": 23412.5, "TAIEX_chg_pct": -0.62, "volume_ratio_5d": 2.1},
    ),
    Observation(
        obs_id="O2",
        source_ref=["S2"],
        topic="us_overnight",
        statement="SOX -1.8%、NDX -0.9%；TSM ADR -1.5%",
        values={"SOX_chg_pct": -1.8, "NDX_chg_pct": -0.9, "TSM_adr_chg_pct": -1.5},
    ),
]
stage("[1] ObservationModule [LLM]")
for o in observations:
    print(f"{o.obs_id} <- {o.source_ref}  values={o.values}")

# --- MarketInferencer stage 1: market_view (posture is a binding commitment) ----------------
market_view = MarketView(
    basis_refs=["O1", "O2"],
    logic="美股半導體回檔（O2）但台股僅溫和收黑（O1），判定中性震盪，換股不改總曝險",
    regime="neutral",
    stance="neutral",
    posture=Posture(net_exposure_intent="hold", target_cash_pct_range=(0.03, 0.08)),
    counter_evidence="SOX 若連跌兩日將轉為 risk_off",
)
# --- MarketInferencer stage 2: per-stock inferences ----------------------------------------
inferences = [
    Inference(
        inf_id="I1",
        premise_refs=["O2"],
        logic="SOX -1.8% 且 TSM ADR -1.5%（O2），2330 開盤承壓；且需釋出資金支應新建倉，"
        "2330 為最大持股、減碼空間最大",
        counter_evidence="台積電基本面展望未變，僅減碼不出清",
    ),
    Inference(
        inf_id="I2",
        premise_refs=["O1"],
        logic=f"{NEW_STOCK} 成交量放大 2.1 倍（O1），資金動能轉強，符合瓶頸動能建倉條件",
        counter_evidence=None,
    ),
    Inference(
        inf_id="I3",
        premise_refs=["O1", "O2"],
        logic="其餘 AI 供應鏈持股無新事證，權重偏離在無交易帶內，維持不動",
        counter_evidence=None,
    ),
]
stage("[2] MarketInferencer [LLM]")
p = market_view.posture
print(f"market_view: regime={market_view.regime} stance={market_view.stance} "
      f"posture={p.net_exposure_intent} cash target "
      f"{pct(p.target_cash_pct_range[0])}-{pct(p.target_cash_pct_range[1])}")  # fmt: skip
for i in inferences:
    print(f"{i.inf_id} <- {i.premise_refs}")

# --- DecisionModule: every holding goes to decisions XOR no_trade_decisions -----------------
decisions = [
    Decision(
        decision_id="D1",
        ticker="2330",
        action="TRIM",
        target_weight=0.22,
        inference_refs=["I1"],
        funding_for=["D2"],  # this sell exists to pay for D2
    ),
    Decision(
        decision_id="D2",
        ticker=NEW_STOCK,
        action="BUY",
        target_weight=0.02,
        inference_refs=["I2"],
    ),
]
no_trade_decisions = [NoTradeDecision(ticker=t, reason_refs=["I3"]) for t in HELD_OTHERS]
stage("[3] DecisionModule [LLM]")
for d in decisions:
    funding = f"  (funds {d.funding_for})" if d.funding_for else ""
    print(f"{d.decision_id} {d.action:8} {d.ticker} -> target {pct(d.target_weight)}"
          f"  <- {d.inference_refs}{funding}")  # fmt: skip
print(f"no_trade: {len(no_trade_decisions)} holdings <- ['I3']")

# =============================================================================================
# [code] STAGES
# =============================================================================================

# --- OrderGenerationModule: official formula only (moves to orders.py in step 2) ------------
orders = []
stage("[4] OrderGeneration [code]  target = floor(w x NAV / close / 1000) x 1000")
for d in decisions:
    price = context.prev_close[d.ticker]
    target = math.floor(d.target_weight * context.prev_nav / price / 1000) * 1000
    current = context.holdings.get(d.ticker, 0)
    delta = target - current
    print(f"{d.decision_id} {d.ticker}: floor({d.target_weight} x {context.prev_nav:,} / {price}"
          f" / 1000) x 1000 = {target:,}; held {current:,} -> {delta:+,}")  # fmt: skip
    if delta == 0:
        continue
    orders.append(
        Order(
            ticker=d.ticker,
            side="BUY" if delta > 0 else "SELL",
            shares=abs(delta),
            decision_ref=d.decision_id,
            derivation_detail=f"floor({d.target_weight}×{context.prev_nav:,}/{price}/1000)×1000"
            f" = {target:,}；現持 {current:,} → {delta:+,}",
        )
    )

# --- What the ConstraintChecker and Validator see: the portfolio after the orders ------------
sim = simulate(context, orders)
stage("[5] Simulation at T-1 close (core.simulate)")
print(f"buy {sim.buy_amount:,} | sell {sim.sell_amount:,} | "
      f"net {sim.net_buy:+,} ({pct(sim.net_buy / sim.nav)} of NAV; hold allows 2%)")  # fmt: skip
print(f"cash {context.cash:,} -> {sim.cash_after:,} ({pct(sim.cash_pct)})")
print(f"holdings {len(context.holdings)} -> {sim.holding_count} | "
      f"2330 weight {pct(sim.weights_after['2330'])} (cap 25%)")  # fmt: skip
without_funding = simulate(context, [o for o in orders if o.decision_ref != "D1"])
print(f"without D1's funding sell, cash would be {pct(without_funding.cash_pct)} "
      f"(< {pct(p.target_cash_pct_range[0])} floor, so the funding gap is real)")  # fmt: skip

# --- Assembler: put every layer together and write the file --------------------------------
plan = DPlan(
    schema_version="4.2",
    doc_type="D-Plan",
    team_id="TEAM_DEMO",
    trade_date=TRADE_DATE.isoformat(),
    sources=sources,
    observations=observations,
    market_view=market_view,
    inferences=inferences,
    decisions=decisions,
    no_trade_decisions=no_trade_decisions,
    orders=orders,
    agent_metadata=AgentMetadata(
        model_provider="google",
        model_version="gemini-demo",
        run_started_at="2026-10-27T05:30:00+08:00",
        run_completed_at="2026-10-27T05:40:00+08:00",
        code_version="git:demo",
    ),
)
OUT_DIR.mkdir(parents=True, exist_ok=True)
plan_path = OUT_DIR / plan.filename
context_path = OUT_DIR / f"context_{TRADE_DATE}.json"
write_dplan(plan, plan_path)
context_path.write_text(context.model_dump_json(indent=2), encoding="utf-8")
assert load_dplan(plan_path) == plan, "round trip changed the plan"

stage("[6] Assembler [code]")
print(f"wrote {plan_path.relative_to(REPO_ROOT)}")
print(f"wrote {context_path.relative_to(REPO_ROOT)}")

# --- Validator: schema -> model -> document rules -> portfolio rules -----------------------
stage("[7] Validator [code]")
report = validate(dump_dplan(plan), filename=plan.filename, context=context)
print(report.summary())
print("=> submit" if report.clean else "=> do NOT submit: retry or fall back")

# =============================================================================================
# WHAT THE VALIDATOR CATCHES: broken copies of the same plan
# =============================================================================================

Breakage = Callable[[dict[str, Any]], None]


def drop_coverage(raw: dict[str, Any]) -> None:
    raw["no_trade_decisions"].pop()


def hand_edit_shares(raw: dict[str, Any]) -> None:
    raw["orders"][0]["shares"] += 1000


def orphan_ref(raw: dict[str, Any]) -> None:
    raw["decisions"][1]["inference_refs"] = ["I9"]


def posture_reduce(raw: dict[str, Any]) -> None:
    raw["market_view"]["posture"]["net_exposure_intent"] = "reduce"


def false_funding_claim(raw: dict[str, Any]) -> None:
    raw["market_view"]["posture"]["target_cash_pct_range"] = [0.02, 0.08]


def overweight_buy(raw: dict[str, Any]) -> None:
    raw["decisions"][1]["target_weight"] = 0.12
    raw["orders"][1]["shares"] = 1_200_000


BREAKAGES: dict[str, Breakage] = {
    "D2 cites an inference that does not exist": orphan_ref,
    "someone hand-edits the 2330 order (+1000 sh)": hand_edit_shares,
    "posture says reduce, but orders net-buy": posture_reduce,
    "funding_for claimed, but cash floor is 2%": false_funding_claim,
    "a holding is missing from no_trade": drop_coverage,
    "D2 bought up to 12% (> 10% cap)": overweight_buy,
}

stage("[8] What the Validator catches")
for title, breakage in BREAKAGES.items():
    raw = copy.deepcopy(dump_dplan(plan))
    breakage(raw)
    findings = validate(raw, context=context).blocking()
    print(f"\n- {title}")
    for f in findings:
        print(f"    [{f.severity}] {f.rule_id}: {f.message}")
