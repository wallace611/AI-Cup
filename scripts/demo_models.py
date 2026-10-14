"""Walk through the D-Plan data flow by hand, using only the models built so far.

Each block stands in for a pipeline stage that does not exist yet (LLM stages, OrderGeneration,
Assembler, Validator). Run with:

    conda activate ai-cup
    python scripts/demo_models.py
"""

import json
import math
from datetime import date

from jsonschema import Draft202012Validator, FormatChecker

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
    load_dplan,
    load_universe,
    write_dplan,
)
from dplan.paths import DPLAN_SCHEMA_PATH, REPO_ROOT

OUT_DIR = REPO_ROOT / "runs" / "demo"

# --- Input 1: sources.json from the separate SourceModule system (opaque dicts) ---------------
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

# --- Input 2: SystemStatus from the ledger (holdings, cash, T-1 closes) -----------------------
context = PortfolioContext(
    trade_date=date(2026, 10, 27),
    prev_nav=102_000_000,
    cash=6_475_000,
    holdings={"2330": 17_000, "2317": 50_000},
    prev_close={"2330": 1480.0, "2317": 210.0, "2891": 42.5},
)

# --- Stage: ObservationModule [LLM] -> facts only ---------------------------------------------
observations = [
    Observation(
        obs_id="O1",
        source_ref=["S1"],
        topic="tw_market",
        statement="TAIEX 收 23,412.5（-0.62%）；金融類股指數 +0.4%",
        values={"TAIEX": 23412.5, "TAIEX_chg_pct": -0.62, "fin_sector_chg_pct": 0.4},
    ),
    Observation(
        obs_id="O2",
        source_ref=["S2"],
        topic="us_overnight",
        statement="SOX -1.8%、NDX -0.9%",
        values={"SOX_chg_pct": -1.8, "NDX_chg_pct": -0.9},
    ),
]

# --- Stage: MarketInferencer [LLM] stage 1 (market_view) and stage 2 (inferences) -------------
market_view = MarketView(
    basis_refs=["O1", "O2"],
    logic="美股半導體回檔（O2）但台股僅溫和收黑、金融逆勢（O1），判定中性震盪",
    regime="neutral",
    stance="neutral",
    posture=Posture(net_exposure_intent="hold", target_cash_pct_range=(0.03, 0.10)),
    counter_evidence=None,
)
inferences = [
    Inference(
        inf_id="I1",
        premise_refs=["O2"],
        logic="SOX -1.8%（O2），半導體核心持股開盤承壓，且需釋出資金支應金融建倉",
        counter_evidence="台積電基本面展望未變，僅減碼不出清",
    ),
    Inference(
        inf_id="I2",
        premise_refs=["O1"],
        logic="金融類股於弱勢盤中逆勢 +0.4%（O1），符合相對強勢建倉條件",
        counter_evidence=None,
    ),
]

# --- Stage: DecisionModule [LLM] ---------------------------------------------------------------
decisions = [
    Decision(
        decision_id="D1",
        ticker="2330",
        action="TRIM",
        target_weight=0.23,
        inference_refs=["I1"],
        funding_for=["D2"],
    ),  # fmt: skip
    Decision(
        decision_id="D2", ticker="2891", action="BUY", target_weight=0.045, inference_refs=["I2"]
    ),  # fmt: skip
]
no_trade_decisions = [NoTradeDecision(ticker="2317", reason_refs=["I2"])]

# --- Stage: OrderGenerationModule [code] (official formula, inlined until Step 2) -------------
orders = []
for d in decisions:
    price = context.prev_close[d.ticker]
    target = math.floor(d.target_weight * context.prev_nav / price / 1000) * 1000
    current = context.holdings.get(d.ticker, 0)
    delta = target - current
    if delta == 0:
        continue
    orders.append(
        Order(
            ticker=d.ticker,
            side="BUY" if delta > 0 else "SELL",
            shares=abs(delta),
            decision_ref=d.decision_id,
            derivation_detail=f"floor({d.target_weight}×{context.prev_nav}/{price}/1000)×1000"
            f" = {target}；現持 {current}",
        )
    )

# --- Stage: Assembler [code] -------------------------------------------------------------------
plan = DPlan(
    schema_version="4.2",
    doc_type="D-Plan",
    team_id="TEAM_DEMO",
    trade_date=context.trade_date.isoformat(),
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
out_path = OUT_DIR / plan.filename
write_dplan(plan, out_path)
print(f"wrote {out_path.relative_to(REPO_ROOT)}")
for o in plan.orders:
    print(f"  {o.side:4} {o.ticker} {o.shares:>7,} shares  (decision {o.decision_ref})")

# --- Stage: Validator [code] (only the JSON Schema part exists today) -------------------------
reloaded = load_dplan(out_path)
assert reloaded == plan, "round trip changed the plan"

with DPLAN_SCHEMA_PATH.open(encoding="utf-8") as f:
    schema = Draft202012Validator(json.load(f), format_checker=FormatChecker())
with out_path.open(encoding="utf-8") as f:
    errors = list(schema.iter_errors(json.load(f)))
print("schema:", "OK" if not errors else [e.message for e in errors])

universe = load_universe()
outside = [o.ticker for o in plan.orders if o.ticker not in universe.tickers]
print("universe:", "OK" if not outside else f"not tradable: {outside}")
