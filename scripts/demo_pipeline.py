"""How to run the whole pipeline for a day in code (the CLI does the same).

    python scripts/demo_pipeline.py           # offline: scripted LLM answers
    python scripts/demo_pipeline.py --live    # the model in config/settings.yaml

Files go to runs/demo/2026-10-28/. The real command is:
    python -m dplan.pipeline --date 2026-10-28 --state <holdings.json>
"""

import json
import sys
from datetime import date

from dplan.decision import DecisionAnswer, DecisionItem, NoTradeItem
from dplan.llm import make_client
from dplan.llm.fake import FakeLLMClient
from dplan.market_inferencer import InferencesAnswer, MarketViewAnswer, StockInference
from dplan.models import Observation, PortfolioContext, load_universe
from dplan.paths import RUNS_DIR
from dplan.pipeline import ObservationStage, run_pipeline
from dplan.settings import load_settings

day = date(2026, 10, 28)
runs_dir = RUNS_DIR / "demo"
day_dir = runs_dir / day.isoformat()
day_dir.mkdir(parents=True, exist_ok=True)

# 1. The inputs a day starts from. Normally: the context stage writes portfolio_context.json,
#    the SourceModule writes sources.json and the ObservationModule writes observations.json.
others = sorted(load_universe().tickers - {"2330"})
held, weak, new = others[:21], others[0], others[21]
context = PortfolioContext(
    trade_date=day,
    prev_nav=1_000_000_000,
    cash=49_200_000,
    holdings={"2330": 160_000, **{t: 340_000 for t in held}},
    prev_close={"2330": 1480.0, new: 100.0, **{t: 100.0 for t in held}},
)
(day_dir / "portfolio_context.json").write_text(context.model_dump_json(), encoding="utf-8")

sources = [
    {"source_id": f"S{n}", "authority": "vendor", "url": f"https://example.com/{n}",
     "content_as_of": "2026-10-14T18:00:00+08:00"}
    for n in (1, 2, 3)
]  # fmt: skip
(day_dir / "sources.json").write_text(json.dumps(sources), encoding="utf-8")

observations = ObservationStage(observations=[
    Observation(obs_id="O1", source_ref=["S1"], topic="us_overnight",
                statement="費城半導體指數 -1.8%、那斯達克 100 -0.9%",
                values={"SOX_chg_pct": -1.8, "NDX_chg_pct": -0.9}),
    Observation(obs_id="O2", source_ref=["S2"], topic="stock_momentum",
                statement=f"{new} 近 5 日成交量放大 2.1 倍", values={"volume_ratio_5d": 2.1}),
    Observation(obs_id="O3", source_ref=["S3"], topic="stock_momentum",
                statement=f"{weak} 近 20 日相對大盤 -3.2%，為持股中最弱",
                values={"alpha_20d_pct": -3.2}),
])  # fmt: skip
(day_dir / "observations.json").write_text(observations.model_dump_json(), encoding="utf-8")

# 2. A client: the real model, or scripted answers for the three LLM calls.
if "--live" in sys.argv:
    client = make_client(load_settings().llm)
else:
    client = FakeLLMClient([
        MarketViewAnswer(
            basis_refs=["O1"], regime="neutral", stance="neutral", net_exposure_intent="hold",
            cash_pct_min=0.03, cash_pct_max=0.08, counter_evidence=None,
            logic="美股半導體隔夜回檔（O1），但未擴散至大盤，判定中性震盪，換股不改總曝險"),
        InferencesAnswer(inferences=[
            StockInference(tickers=[new], premise_refs=["O2"], conclusion="新建倉候選",
                           counter_evidence=None, logic=f"{new} 成交量放大 2.1 倍（O2），動能轉強"),
            StockInference(tickers=[weak], premise_refs=["O3"], conclusion="減碼讓出資金",
                           counter_evidence=None, logic=f"{weak} 相對大盤 -3.2%（O3），持股中最弱"),
            StockInference(tickers=["2330", *held], premise_refs=["O1"], conclusion="維持",
                           counter_evidence=None, logic="其餘持股無個別新事證，美股回檔（O1）有限"),
        ]),
        DecisionAnswer(
            decisions=[
                DecisionItem(ticker=weak, action="SELL_ALL", target_weight=0, inference_refs=["I2"],
                             funding_for=[new]),
                DecisionItem(ticker=new, action="BUY", target_weight=0.034, inference_refs=["I1"]),
            ],
            no_trade=[NoTradeItem(ticker=t, reason_refs=["I3"]) for t in ["2330", *held[1:]]],
        ),
    ])  # fmt: skip

# 3. Run from the analysis stage (context, sources and observations are already there).
report = run_pipeline(
    day,
    engine="llm",
    client=client,
    team_id=load_settings().team_id,
    from_stage="analysis",
    runs_dir=runs_dir,
)

# 4. The Validator's verdict on the final file decides whether a human may upload it.
print("upload allowed:", report.clean)
print("files:", sorted(p.name for p in day_dir.iterdir()))
