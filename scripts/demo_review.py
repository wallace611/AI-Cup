"""How to run the review stage in code: the quant plan, the LLM's choices, the plan made with them.

Uses FakeLLMClient with a hand-written answer, so it needs no key and costs nothing; for the real
model use `client = make_client(load_settings().llm)`. Writes to runs/demo/. Needs data/tej/.

python scripts/demo_review.py
"""

from datetime import date

from dplan.briefing import load_strategy
from dplan.context import prepare_context
from dplan.llm.fake import FakeLLMClient
from dplan.models import load_universe
from dplan.paths import RUNS_DIR
from dplan.pipeline import load_benchmarks
from dplan.quant.config import load_review_config
from dplan.quant.day import all_cash_pack, prepare_day, run_quant
from dplan.quant.reasoning import quant_observations, stock_obs_id
from dplan.quant.review import options, review_codes
from dplan.review import MarketAnswer, ReviewAnswer, StockAnswer, review_plan

runs, day = RUNS_DIR / "demo", date(2026, 10, 1)
universe, benchmarks, cfg = load_universe(), load_benchmarks(), load_review_config()

# 1. The quant stage's plan for an all-cash day (the initial build).
context, _ = prepare_context(day, datapack=None, team_id="TEAM_DEMO", universe=universe)
pack = all_cash_pack(context, "TEAM_DEMO")
plan = run_quant(context, pack, team_id="TEAM_DEMO", runs_dir=runs, universe=universe,
                 benchmarks=benchmarks)  # fmt: skip

# 2. What the model may choose for each stock, and the facts it may cite.
for code in review_codes(plan)[:3]:
    print(code, options(code, plan, cfg))
facts = quant_observations(plan, universe)

# 3. The model's answer: here by hand, skipping the first buy and following the rest.
skipped = plan.rows[0].code
answer = ReviewAnswer(
    market=MarketAnswer(basis_refs=["O501"], regime="neutral", stance="aggressive",
                        logic="研究池過半站上 20 日均線，依量化計畫首日建倉。",
                        counter_evidence=None),
    stocks=[StockAnswer(ticker=c, choice="skip" if c == skipped else "follow",
                        premise_refs=[stock_obs_id(c, universe)], counter_evidence=None,
                        logic=f"{c} 的量化總分與族群輪動支持計畫中的配置。")
            for c in review_codes(plan)],
)  # fmt: skip
client = FakeLLMClient([answer])

# 4. The review: checked choices, and the plan SWAP makes with them (another stock replaces it).
prepared = prepare_day(context, pack, team_id="TEAM_DEMO", runs_dir=runs, universe=universe,
                       benchmarks=benchmarks)  # fmt: skip
result, planned = review_plan(client, prepared, plan, observations=facts, news=[],
                              strategy=load_strategy(), cfg=cfg)  # fmt: skip
print("changed:", {c: x for c, x in result.choices.items() if x != "follow"})
print("bought instead:", {r.code for r in planned.plan.rows} - {r.code for r in plan.rows})
print("plan passes the rules:", planned.plan.ready)

# 5. In the pipeline this is the `review` stage of the default `agent` engine:
#    run_pipeline(day, team_id="TEAM_DEMO", client=client, runs_dir=runs)
