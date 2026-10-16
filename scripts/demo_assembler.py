"""How to assemble the stage outputs into one D-Plan.

python scripts/demo_assembler.py
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from dplan.assembler import (
    LLMCall,
    StageOutputs,
    assemble,
    build_metadata,
    git_code_version,
)
from dplan.models import (
    Decision,
    Inference,
    MarketView,
    NoTradeDecision,
    Observation,
    Posture,
    dump_dplan,
    load_portfolio_context,
    write_dplan,
)
from dplan.orders import generate_orders
from dplan.paths import REPO_ROOT
from dplan.validator import validate

context = load_portfolio_context(REPO_ROOT / "tests" / "fixtures" / "context_2026-10-27.json")

# 1. What the stages hand over. Ids are whatever the LLM produced, I5 is cited by no decision,
#    and the sources carry an internal field (raw_text) that must not reach the D-Plan.
sources = [
    {"source_id": "S8", "authority": "vendor", "url": "https://example.com/us-close",
     "content_as_of": "2026-10-23T05:00:00+08:00", "raw_text": "SOX -1.8% ..."},
    {"source_id": "S11", "authority": "media", "url": "https://example.com/ai-capex",
     "content_as_of": "2026-10-23T21:00:00+08:00", "raw_text": "..."},
]  # fmt: skip
observations = [
    Observation(obs_id="O7", source_ref=["S8"], topic="us_overnight",
                statement="SOX -1.8%", values={"SOX_chg_pct": -1.8}),
    Observation(obs_id="O9", source_ref=["S11"], topic="news",
                statement="雲端業者上修 AI 資本支出 15%", values={"capex_revision_pct": 15}),
]  # fmt: skip
market_view = MarketView(
    basis_refs=["O7"], regime="neutral", stance="neutral", counter_evidence=None,
    logic="美股半導體指數隔夜回檔 1.8%（O7），短線偏空，小幅降低曝險",
    posture=Posture(net_exposure_intent="reduce", target_cash_pct_range=(0.05, 0.25)),
)  # fmt: skip
inferences = [
    Inference(inf_id="I4", premise_refs=["O7"],
              logic="SOX 下跌 1.8%（O7），2330 開盤承壓，最大持股小幅減碼", counter_evidence=None),
    Inference(inf_id="I5", premise_refs=["O9"],
              logic="AI 資本支出上修（O9），長線利多伺服器鏈，但今日不交易", counter_evidence=None),
]  # fmt: skip
decisions = [
    Decision(decision_id="D3", ticker="2330", action="TRIM", target_weight=0.23,
             inference_refs=["I4"]),
]  # fmt: skip
no_trade = [NoTradeDecision(ticker=t, reason_refs=["I4"]) for t in ("2317", "2412")]
outputs = StageOutputs(
    sources=sources,
    observations=observations,
    market_view=market_view,
    inferences=inferences,
    decisions=decisions,
    no_trade_decisions=no_trade,
    orders=generate_orders(decisions, context),
)

# 2. agent_metadata: one LLMCall per LLM call (taken from each LLMResult).
#    A real run passes taipei_now() for both times; fixed times keep this demo valid any day.
calls = [
    LLMCall(provider="google", model_version="gemini-demo", input_tokens=9000, output_tokens=900),
    LLMCall(provider="google", model_version="gemini-demo", input_tokens=7000, output_tokens=1200),
]
metadata = build_metadata(
    calls,
    run_started_at=datetime(2026, 10, 26, 20, 0, tzinfo=ZoneInfo("Asia/Taipei")),
    run_completed_at=datetime(2026, 10, 26, 20, 12, tzinfo=ZoneInfo("Asia/Taipei")),
    code_version=git_code_version(),
)

# 3. Assemble: drops what nothing cites, strips internal source fields, renumbers from 1.
plan = assemble(outputs, team_id="TEAM_DEMO", trade_date="2026-10-27", metadata=metadata)
print("sources:", plan.sources)
print("observations:", [(o.obs_id, o.source_ref) for o in plan.observations])
print("inferences:", [(i.inf_id, i.premise_refs) for i in plan.inferences])
print("decisions:", [(d.decision_id, d.inference_refs) for d in plan.decisions])
print("orders:", [(o.decision_ref, o.side, o.ticker, o.shares) for o in plan.orders])
print("tokens:", plan.agent_metadata.input_tokens, plan.agent_metadata.output_tokens)

# 4. Write the file and hand it to the Validator.
out = REPO_ROOT / "runs" / "demo" / plan.filename
out.parent.mkdir(parents=True, exist_ok=True)
write_dplan(plan, out)
print(validate(dump_dplan(plan), filename=plan.filename).summary())
