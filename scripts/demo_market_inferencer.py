"""How to run the MarketInferencer (market view + stock inferences) in code.

python scripts/demo_market_inferencer.py           # offline: scripted answers
python scripts/demo_market_inferencer.py --live    # the model in config/settings.yaml
"""

import sys
from datetime import date

from dplan.briefing import load_strategy, recent_plans
from dplan.llm import make_client
from dplan.llm.fake import FakeLLMClient
from dplan.market_inferencer import (
    InferencesAnswer,
    MarketViewAnswer,
    StockInference,
    infer_market,
)
from dplan.models import Observation, PortfolioContext, load_universe
from dplan.settings import load_settings

universe = load_universe()

# 1. Inputs: the portfolio after T-1 (2330 + 21 holdings) and today's observations.
held = sorted(universe.tickers - {"2330"})[:21]
context = PortfolioContext(
    trade_date=date(2026, 10, 28),
    prev_nav=1_000_000_000,
    cash=49_200_000,
    holdings={"2330": 160_000, **{t: 340_000 for t in held}},
    prev_close={"2330": 1480.0, **{t: 100.0 for t in held}},
)
observations = [
    Observation(obs_id="O1", source_ref=["S1"], topic="us_overnight",
                statement="費城半導體指數 -1.8%、那斯達克 100 -0.9%",
                values={"SOX_chg_pct": -1.8, "NDX_chg_pct": -0.9}),
    Observation(obs_id="O2", source_ref=["S2"], topic="tw_futures",
                statement="台指期夜盤收 23,290 點，跌 0.5%", values={"TXF_night_chg_pct": -0.5}),
    Observation(obs_id="O3", source_ref=["S3"], topic="stock_momentum",
                statement="2330 近 20 日相對大盤超額報酬 +4.2%", values={"alpha_20d_pct": 4.2}),
]  # fmt: skip

# 2. A client: the real model, or scripted answers for the two stages.
if "--live" in sys.argv:
    client = make_client(load_settings().llm)
else:
    client = FakeLLMClient(
        [
            MarketViewAnswer(
                basis_refs=["O1", "O2"], regime="neutral", stance="neutral",
                net_exposure_intent="hold", cash_pct_min=0.03, cash_pct_max=0.08,
                logic="美股半導體回檔（O1），台指期夜盤小跌（O2），判定中性震盪，維持曝險",
                counter_evidence="SOX 若連跌兩日將轉為 risk_off",
            ),
            InferencesAnswer(inferences=[
                StockInference(
                    tickers=["2330"], premise_refs=["O1", "O3"], conclusion="維持",
                    logic="2330 相對大盤仍強（O3），美股回檔（O1）屬短線波動，維持部位",
                    counter_evidence="SOX 若續跌，2330 可能補跌",
                ),
                StockInference(
                    tickers=held, premise_refs=["O2"], conclusion="維持", counter_evidence=None,
                    logic="其餘持股無個別新事證，夜盤跌幅有限（O2），維持既有配置",
                ),
            ]),
        ]
    )  # fmt: skip

# 3. Run both stages. Recent plans (runs/<date>/D-Plan_*.json) keep the view from flip-flopping.
analysis = infer_market(
    client,
    observations=observations,
    context=context,
    universe=universe,
    strategy=load_strategy(),
    recent=recent_plans(context.trade_date),
)

# 4. The market view and its binding posture.
view = analysis.market_view
print(
    view.regime, view.stance, view.posture.net_exposure_intent, view.posture.target_cash_pct_range
)
print(view.logic)

# 5. The inferences, with the stocks each one covers (for the DecisionModule).
for inference in analysis.inferences:
    covered = analysis.inference_tickers[inference.inf_id]
    print(inference.inf_id, inference.premise_refs, covered[:3], "...", inference.conclusion)

# 6. Every call made, for agent_metadata.
print([(c.model_version, c.input_tokens, c.output_tokens) for c in analysis.llm_calls])
