"""The reasoning stage: a quant plan becomes D-Plan layers that pass the ConstraintChecker and the
Validator; coverage, posture, funding_for and the regime rule."""

from datetime import date, datetime
from pathlib import Path

import pytest

from dplan.assembler import TAIPEI, StageOutputs, assemble, build_metadata
from dplan.core.simulate import simulate
from dplan.market_data import DailyQuotes
from dplan.models import PortfolioContext, load_universe, write_dplan
from dplan.quant.basket import encode_weight
from dplan.quant.data import ADJUSTED, INSTITUTIONAL, REVENUE, UNADJUSTED
from dplan.quant.day import (
    GroupScore,
    MarketFacts,
    Opportunity,
    PlanRow,
    QuantPlan,
    StockFacts,
    TejSource,
)
from dplan.quant.reasoning import build_reasoning, regime
from dplan.validator import validate_file

UNIVERSE = load_universe()
CODES = sorted(UNIVERSE.tickers)
TRADE = date(2026, 10, 28)
NAV = 1_000_000_000
QUOTES = DailyQuotes(
    date=date(2026, 10, 27),
    fetched_at=datetime(2026, 10, 27, 18, 0).astimezone(),
    urls=["https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date=20261027",
          "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date=2026/10/27"],
    quotes={},
)  # fmt: skip
TEJ = [
    TejSource(dataset=name, files=1, sha256="0" * 64)
    for name in (ADJUSTED, UNADJUSTED, INSTITUTIONAL, REVENUE)
]


def facts(code: str, **scores: float) -> StockFacts:
    return StockFacts(
        code=code, name=UNIVERSE.get(code).name, group="AI 伺服器", close=100.0,
        facts={"ret20_pct": 3.1, "ma_distance_atr": 0.8, "foreign_5d_pct": 2.0,
               "trust_5d_pct": 0.5, "weight_pct": 4.5},
        scores={"S": 0.3, "rank": 5.0, "H_tilde": 0.2, "rm20": 1.1, "K": 0.2, **scores},
        statuses={"hold": "HOLD"}, notes={"hold": "healthy"},
    )  # fmt: skip


def row(code: str, action: str, origin: str, shares: int, target: int) -> PlanRow:
    weight = 0.0 if target == 0 else encode_weight(target, 100.0, NAV, 0.10)
    return PlanRow(code=code, action=action, origin=origin, shares=shares,
                   target_shares=target, target_weight=weight)  # fmt: skip


def plan(holdings: dict[str, int], rows: list[PlanRow], **kw) -> QuantPlan:  # noqa: ANN003
    codes = {*holdings, *(r.code for r in rows)}
    base = {
        "trade_date": TRADE, "as_of": date(2026, 10, 27), "mode": "SIGNAL_BUY",
        "data_snapshot": "x" * 64, "tej_files": TEJ, "revenue_published": None,
        "market": MarketFacts(pool_size=106, above_ma20=70, median_ret20_pct=2.5,
                              top_groups=[GroupScore(name="AI 伺服器", score=0.4, rs20_pct=6.0)]),
        "holdings": holdings, "rows": rows, "stocks": {c: facts(c) for c in codes},
        "intent": "hold", "net_exposure": 0.0, "cash_after": 0.1, "holdings_after": 20,
        "opportunity": None, "compliance_fill": [], "problems": [], "advisories": [],
        "findings": [],
    }  # fmt: skip
    return QuantPlan(**(base | kw))


def context(holdings: dict[str, int], cash: int) -> PortfolioContext:
    return PortfolioContext(trade_date=TRADE, prev_nav=NAV, cash=cash, holdings=holdings,
                            prev_close=dict.fromkeys(CODES, 100.0))  # fmt: skip


HELD = {c: 450_000 for c in CODES[:20]}  # 20 x 4.5%, cash 10%


def test_a_plan_becomes_layers_that_pass_the_checker_and_the_validator(tmp_path: Path) -> None:
    rows = [
        row(CODES[0], "SELL_ALL", "RISK_EXIT", 450_000, 0),
        row(CODES[30], "BUY", "REPLACEMENT_OR_CASH_ALLOCATION", 0, 100_000),
    ]
    p = plan(HELD, rows, intent="reduce", net_exposure=-0.035)
    p.stocks[CODES[0]].statuses.update(trigger="HARD_RISK", sell="SELL_ALL_CANDIDATE")
    ctx = context(HELD, 100_000_000)
    r = build_reasoning(p, ctx, QUOTES, UNIVERSE, benchmarks=[])
    assert r.constraints.passed, r.constraints.feedback()

    proposal = r.constraints.proposal
    assert {d.ticker for d in proposal.decisions} == {CODES[0], CODES[30]}
    assert {n.ticker for n in proposal.no_trade_decisions} == set(CODES[1:20])  # all covered
    assert r.market_view.posture.net_exposure_intent == "reduce"
    assert r.market_view.stance == "defensive" and r.market_view.regime == "risk_on"
    low, high = r.market_view.posture.target_cash_pct_range
    assert low <= simulate(ctx, proposal.orders, include_fees=True).cash_pct <= high
    assert not any("healthy" in i.logic for i in r.inferences)  # module reasons in Chinese

    now = datetime(2026, 10, 28, 7, 0, tzinfo=TAIPEI)  # the morning of the trade date
    metadata = build_metadata(
        [], run_started_at=now, run_completed_at=now, code_version="git:test", no_llm_model="q-1"
    )
    outputs = StageOutputs(
        sources=r.sources, observations=r.observations, market_view=r.market_view,
        inferences=r.inferences, decisions=proposal.decisions,
        no_trade_decisions=proposal.no_trade_decisions, orders=proposal.orders,
    )  # fmt: skip
    dplan = assemble(outputs, team_id="TEAM_TEST", trade_date=TRADE.isoformat(), metadata=metadata)
    path = tmp_path / dplan.filename
    write_dplan(dplan, path)
    report = validate_file(path, context=ctx, universe=UNIVERSE, benchmarks=[])
    assert report.clean, report.summary()
    assert dplan.agent_metadata.model_provider == "other"


@pytest.mark.parametrize(("cash", "funded"), [(26_000_000, True), (100_000_000, False)])
def test_funding_for_only_when_the_gap_is_real(cash: int, funded: bool) -> None:
    # Swap 1% out for 1.5% in. With 2.6% cash the buy needs the sale (without it cash would be
    # 1.1%, under the 2% floor): a real gap. With 10% cash it does not.
    held = {c: 450_000 for c in CODES[:19]} | {CODES[19]: 100_000}  # the 1% one swaps out
    rows = [
        row(CODES[19], "SELL_ALL", "OPPORTUNITY_OUT", 100_000, 0),
        row(CODES[40], "BUY", "OPPORTUNITY_IN", 0, 150_000),
    ]
    opportunity = Opportunity(old=CODES[19], new=CODES[40], delta_q=0.4, streak=2)
    p = plan(held, rows, opportunity=opportunity)
    r = build_reasoning(p, context(held, cash), QUOTES, UNIVERSE, benchmarks=[])
    assert r.constraints.passed, r.constraints.feedback()
    out = next(d for d in r.constraints.proposal.decisions if d.ticker == CODES[19])
    buy = next(d for d in r.constraints.proposal.decisions if d.ticker == CODES[40])
    assert (out.funding_for == [buy.decision_id]) is funded


def test_regime_rule() -> None:
    def market(above: int, median: float) -> QuantPlan:
        m = MarketFacts(pool_size=100, above_ma20=above, median_ret20_pct=median, top_groups=[])
        return plan(HELD, [], market=m)

    assert regime(market(60, 0.5)) == "risk_on"
    assert regime(market(60, -0.5)) == "neutral"
    assert regime(market(40, -0.5)) == "risk_off"
    assert regime(market(50, 3.0)) == "neutral"
