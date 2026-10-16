"""How to run the DecisionModule in code: market analysis in, checked decisions and orders out.

python scripts/demo_decision.py           # offline: a scripted answer
python scripts/demo_decision.py --live    # the model in config/settings.yaml
"""

import sys
from datetime import date

from dplan.briefing import load_strategy
from dplan.decision import DecisionAnswer, DecisionItem, NoTradeItem, decide
from dplan.llm import make_client
from dplan.llm.fake import FakeLLMClient
from dplan.market_inferencer import MarketAnalysis
from dplan.models import Inference, MarketView, PortfolioContext, Posture, load_universe
from dplan.settings import load_settings

universe = load_universe()

# 1. The portfolio after T-1: 2330 at 23.7%, 21 stocks at 3.4%, cash 4.9%.
held = sorted(universe.tickers - {"2330"})[:21]
weak, new = held[0], sorted(universe.tickers - {"2330"})[21]
context = PortfolioContext(
    trade_date=date(2026, 10, 28),
    prev_nav=1_000_000_000,
    cash=49_200_000,
    holdings={"2330": 160_000, **{t: 340_000 for t in held}},
    prev_close={"2330": 1480.0, new: 100.0, **{t: 100.0 for t in held}},
)

# 2. The MarketInferencer's output (normally from infer_market).
analysis = MarketAnalysis(
    market_view=MarketView(
        basis_refs=["O1"], regime="neutral", stance="neutral", counter_evidence=None,
        logic="美股半導體回檔但台股僅溫和收黑（O1），判定中性震盪，換股不改總曝險",
        posture=Posture(net_exposure_intent="hold", target_cash_pct_range=(0.03, 0.08)),
    ),
    inferences=[
        Inference(inf_id="I1", premise_refs=["O1"], counter_evidence=None, conclusion="維持",
                  logic="2330 相對大盤仍強，美股回檔屬短線波動，維持部位"),
        Inference(inf_id="I2", premise_refs=["O1"], counter_evidence=None, conclusion="維持",
                  logic="其餘持股無個別新事證，美股回檔幅度有限，維持既有配置"),
        Inference(inf_id="I3", premise_refs=["O2"], counter_evidence=None, conclusion="減碼",
                  logic=f"{weak} 近 20 日相對大盤 -3.2%（O2），為持股中最弱，優先讓出資金"),
        Inference(inf_id="I4", premise_refs=["O3"], counter_evidence=None, conclusion="新建倉候選",
                  logic=f"{new} 成交量放大 2.1 倍（O3），資金動能轉強，符合瓶頸動能建倉條件"),
    ],
    inference_tickers={"I1": ["2330"], "I2": held, "I3": [weak], "I4": [new]},
    llm_calls=[],
)  # fmt: skip

# 3. A client: the real model, or a scripted answer.
if "--live" in sys.argv:
    client = make_client(load_settings().llm)
else:
    client = FakeLLMClient([DecisionAnswer(
        decisions=[
            DecisionItem(ticker=weak, action="TRIM", target_weight=0.014, inference_refs=["I3"],
                         funding_for=[new]),
            DecisionItem(ticker=new, action="BUY", target_weight=0.02, inference_refs=["I4"]),
        ],
        no_trade=[NoTradeItem(ticker=t, reason_refs=["I1" if t == "2330" else "I2"])
                  for t in ["2330", *held[1:]]],
    )])  # fmt: skip

# 4. Decide. A violation goes back to the model with the reasons (up to 3 retries);
#    if it still fails, AnswerRejectedError is raised.
result = decide(
    client,
    analysis=analysis,
    context=context,
    universe=universe,
    strategy=load_strategy(),
    benchmarks=[],  # active ETF holdings, when we have them
)

# 5. The checked decisions, the orders from the official formula, and the simulated cash.
proposal = result.constraints.proposal
for d in proposal.decisions:
    print(d.decision_id, d.action, d.ticker, d.target_weight, d.inference_refs, d.funding_for)
for o in proposal.orders:
    print(o.decision_ref, o.side, o.ticker, o.shares)
sim = result.constraints.simulation
print("no_trade:", len(proposal.no_trade_decisions), "| cash after:", f"{sim.cash_pct:.2%}")
print("LLM calls:", len(result.llm_calls))
