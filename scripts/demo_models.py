"""How to use the D-Plan models in code: read, inspect, build, write.

python scripts/demo_models.py
"""

from pydantic import ValidationError

from dplan.models import Decision, load_dplan, load_universe, write_dplan
from dplan.paths import REPO_ROOT

# 1. Read a D-Plan file into a DPlan object (a wrong format raises ValidationError).
plan = load_dplan(REPO_ROOT / "tests" / "fixtures" / "D-Plan_TEAM_042_2026-10-27.json")

# 2. Every layer is a typed attribute.
print("file name:", plan.filename)
print("posture:", plan.market_view.posture.net_exposure_intent)
first = plan.decisions[0]
print("first decision:", first.decision_id, first.action, first.ticker, first.target_weight)
print("sources stay plain dicts:", plan.sources[0]["source_id"], plan.sources[0]["url"])

# 3. Build a layer yourself; the schema limits are checked immediately.
decision = Decision(
    decision_id="D1", ticker="2330", action="TRIM", target_weight=0.23, inference_refs=["I1"]
)
print("built:", decision)
try:
    Decision(
        decision_id="D1", ticker="2330", action="BUY", target_weight=0.3, inference_refs=["I1"]
    )
except ValidationError as e:
    print("target_weight 0.3 is refused:", e.errors()[0]["msg"])

# 4. Write it back out (same content when read again).
out = REPO_ROOT / "runs" / "demo" / plan.filename
out.parent.mkdir(parents=True, exist_ok=True)
write_dplan(plan, out)
print("round trip unchanged:", load_dplan(out) == plan)

# 5. The 150-stock universe is a model too.
universe = load_universe()
print("2330 is", universe.get("2330").name, "| universe size:", len(universe.tickers))
