"""DecisionModule: id assignment, ConstraintChecker feedback, retries, citation checks."""

import pytest

from conftest import HELD, NEW, make_context
from dplan.briefing import load_strategy
from dplan.decision import DecisionAnswer, DecisionItem, NoTradeItem, decide, net_flow_budget
from dplan.llm.checked import AnswerRejectedError
from dplan.llm.fake import FakeLLMClient
from dplan.market_inferencer import MarketAnalysis
from dplan.models import Inference, MarketView, Posture, load_universe

WEAK = HELD[0]  # the holding we trim to pay for NEW

ANALYSIS = MarketAnalysis(
    market_view=MarketView(
        basis_refs=["O1"],
        logic="美股半導體回檔但台股僅溫和收黑，判定中性震盪，換股不改總曝險",
        regime="neutral",
        stance="neutral",
        posture=Posture(net_exposure_intent="hold", target_cash_pct_range=(0.03, 0.08)),
        counter_evidence=None,
    ),
    inferences=[
        Inference(
            inf_id="I1",
            premise_refs=["O2"],
            counter_evidence=None,
            logic=f"{NEW} 成交量放大 2.1 倍（O2），資金動能轉強，可新建倉",
        ),
        Inference(
            inf_id="I2",
            premise_refs=["O1"],
            counter_evidence=None,
            logic="其餘持股無個別新事證，美股回檔幅度有限，維持既有配置",
        ),
        Inference(
            inf_id="I3",
            premise_refs=["O3"],
            counter_evidence=None,
            logic=f"{WEAK} 近 20 日相對大盤 -3.2%（O3），為持股中最弱，優先讓出資金",
        ),
    ],  # fmt: skip
    inference_tickers={"I1": [NEW], "I2": list(HELD), "I3": [WEAK]},
    llm_calls=[],
)

GOOD = DecisionAnswer(
    decisions=[
        DecisionItem(
            ticker=WEAK,
            action="TRIM",
            target_weight=0.018,
            inference_refs=["I3"],
            funding_for=[NEW],
        ),
        DecisionItem(ticker=NEW, action="BUY", target_weight=0.025, inference_refs=["I1"]),
    ],  # fmt: skip
    no_trade=[NoTradeItem(ticker=t, reason_refs=["I2"]) for t in HELD[1:]],
)


def run(*answers: DecisionAnswer):  # noqa: ANN201
    client = FakeLLMClient(list(answers))
    result = decide(
        client,
        analysis=ANALYSIS,
        context=make_context(),
        universe=load_universe(),
        strategy=load_strategy(),
        benchmarks=[],
    )
    return result, client


def test_good_answer_passes_with_ids_and_orders() -> None:
    result, client = run(GOOD)
    proposal = result.constraints.proposal
    assert [(d.decision_id, d.ticker) for d in proposal.decisions] == [("D1", WEAK), ("D2", NEW)]
    assert proposal.decisions[0].funding_for == ["D2"]
    assert [(o.side, o.ticker, o.shares) for o in proposal.orders] == [
        ("SELL", WEAK, 200_000),
        ("BUY", NEW, 250_000),
    ]
    assert result.constraints.passed and len(result.llm_calls) == 1


def test_prompt_shows_holdings_inferences_and_cash_range() -> None:
    _, client = run(GOOD)
    prompt = client.prompts[0]
    assert f"I3 | about: {WEAK}" in prompt
    assert "weight 3.80%" in prompt
    assert "within 3.00% to 8.00% of NAV" in prompt


def test_violation_is_sent_back_and_fixed() -> None:
    missing_one = GOOD.model_copy(update={"no_trade": GOOD.no_trade[1:]})
    result, client = run(missing_one, GOOD)
    assert result.constraints.passed and len(result.llm_calls) == 2
    retry = client.prompts[1]
    assert "[COVERAGE]" in retry
    assert f"D1 = TRIM {WEAK}" in retry  # ids are explained, since the model never saw them


def test_gives_up_after_three_retries() -> None:
    greedy = GOOD.model_copy(
        update={"decisions": [GOOD.decisions[0], GOOD.decisions[1].model_copy(
            update={"target_weight": 0.12})]}
    )  # fmt: skip
    with pytest.raises(AnswerRejectedError, match="WEIGHT_LIMIT") as caught:
        run(greedy, greedy, greedy, greedy)
    assert len(caught.value.calls) == 4


def test_decision_must_cite_an_inference_about_its_stock() -> None:
    wrong = GOOD.model_copy(
        update={"decisions": [GOOD.decisions[0], GOOD.decisions[1].model_copy(
            update={"inference_refs": ["I2"]})]}
    )  # fmt: skip
    with pytest.raises(AnswerRejectedError, match=f"none of them is about {NEW}"):
        run(wrong, wrong, wrong, wrong)


def test_funding_for_must_name_a_buy_in_the_answer() -> None:
    orphan = GOOD.model_copy(
        update={"decisions": [GOOD.decisions[0].model_copy(update={"funding_for": ["2330"]}),
                              GOOD.decisions[1]]}
    )  # fmt: skip
    with pytest.raises(AnswerRejectedError, match="which have no BUY/ADD decision"):
        run(orphan, orphan, orphan, orphan)


def test_decision_without_an_order_belongs_in_no_trade() -> None:
    idle = DecisionAnswer(
        decisions=[DecisionItem(ticker=WEAK, action="TRIM", target_weight=0.038,
                                inference_refs=["I3"])],
        no_trade=GOOD.no_trade,
    )  # fmt: skip
    with pytest.raises(AnswerRejectedError, match="produces no order"):
        run(idle, idle, idle, idle)


def test_decision_tickers_are_an_enum_of_the_universe() -> None:
    outside = GOOD.model_copy(
        update={"decisions": [GOOD.decisions[0], GOOD.decisions[1].model_copy(
            update={"ticker": "9999"})]}
    )  # fmt: skip
    with pytest.raises(AnswerRejectedError, match=r"could not be read.*decisions\.1\.ticker"):
        run(outside, outside, outside, outside)


# --- Net-buying budget -------------------------------------------------------------------------


def posture(intent: str, low: float, high: float) -> Posture:
    return Posture(net_exposure_intent=intent, target_cash_pct_range=(low, high))


def test_budget_follows_cash_range_and_intent() -> None:
    nav = 1_000_000_000
    # The 2026-06-18 dry-run case: cash 7.21%, increase, cash must end within 5%-12%.
    context = make_context(cash=72_100_000)
    least, most = net_flow_budget(context, posture("increase", 0.05, 0.12))
    assert least == 0  # increase: some net buying
    assert most == pytest.approx(0.0211 * nav)  # 7.21% - 5% - 0.1% fee buffer
    # reduce: net selling, at least enough to lift cash from 7.21% to 10% (plus the buffer).
    least, most = net_flow_budget(context, posture("reduce", 0.10, 0.15))
    assert (least, most) == (pytest.approx(-0.0779 * nav), pytest.approx(-0.0289 * nav))
    # hold: within +-2% of NAV.
    least, most = net_flow_budget(make_context(), posture("hold", 0.0, 0.25))
    assert (least, most) == (pytest.approx(-0.02 * nav), pytest.approx(0.02 * nav))


def test_prompt_states_the_budget() -> None:
    _, client = run(GOOD)
    assert "Net buying = total bought - total sold" in client.prompts[0]
    assert "at most +1.90% of NAV" in client.prompts[0]  # cash 5%, floor 3%, 0.1% buffer


def test_cash_violation_comes_back_with_how_much_to_cut() -> None:
    greedy = GOOD.model_copy(
        update={"decisions": [GOOD.decisions[0], GOOD.decisions[1].model_copy(
            update={"target_weight": 0.09})]}
    )  # fmt: skip
    with pytest.raises(AnswerRejectedError) as caught:
        run(greedy, greedy, greedy, greedy)
    [hint] = [p for p in caught.value.problems if p.startswith("[BUDGET]")]
    assert "allowed -2.00% to +1.90%: cut about" in hint


# --- Answer format problems -------------------------------------------------------------------


def test_funding_for_is_limited_to_five_by_the_answer_schema() -> None:
    six = GOOD.model_copy(
        update={"decisions": [GOOD.decisions[0].model_copy(
            update={"funding_for": [NEW, *HELD[1:6]]}), GOOD.decisions[1]]}
    )  # fmt: skip
    with pytest.raises(AnswerRejectedError, match="funding_for"):
        run(six, six, six, six)


def test_format_and_cash_problems_come_back_together() -> None:
    both = GOOD.model_copy(
        update={"decisions": [
            GOOD.decisions[0].model_copy(update={"funding_for": ["2330"]}),  # no such buy
            GOOD.decisions[1].model_copy(update={"target_weight": 0.09}),  # far over budget
        ]}
    )  # fmt: skip
    with pytest.raises(AnswerRejectedError) as caught:
        run(both, both, both, both)
    first = caught.value.rejected[0].problems
    assert any("which have no BUY/ADD decision" in p for p in first)
    assert any(p.startswith("[BUDGET]") for p in first)


def test_decision_calls_carry_their_stage_name() -> None:
    _, client = run(GOOD)
    assert client.stages == ["decision"]
