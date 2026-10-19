"""MarketInferencer: two stages with FakeLLMClient, checks, retry with feedback, briefing."""

import json
from datetime import date
from pathlib import Path

import pytest

from conftest import HELD, NEW, TEAM_042, make_context
from dplan.briefing import history_text, load_strategy, portfolio_text, recent_plans
from dplan.llm.checked import AnswerRejectedError
from dplan.llm.fake import FakeLLMClient
from dplan.market_inferencer import (
    ATTEMPTS,
    InferencesAnswer,
    MarketViewAnswer,
    StockInference,
    infer_market,
    inferences_answer_for,
)
from dplan.models import Observation, load_dplan, load_universe, write_dplan

OBSERVATIONS = [
    Observation(obs_id="O1", source_ref=["S1"], topic="us_overnight",
                statement="SOX -1.8%、NDX -0.9%", values={"SOX_chg_pct": -1.8}),
    Observation(obs_id="O2", source_ref=["S2"], topic="stock_momentum",
                statement=f"{NEW} 近 5 日成交量放大 2.1 倍", values={"volume_ratio_5d": 2.1}),
]  # fmt: skip

VIEW = MarketViewAnswer(
    basis_refs=["O1"],
    logic="美股半導體隔夜回檔（O1），但未擴散至大盤，判定中性震盪，維持曝險",
    regime="neutral",
    stance="neutral",
    net_exposure_intent="hold",
    cash_pct_min=0.03,
    cash_pct_max=0.08,
    counter_evidence="SOX 若連跌兩日將轉為 risk_off",
)
INFERENCES = InferencesAnswer(
    inferences=[
        StockInference(
            tickers=[NEW],
            premise_refs=["O2"],
            logic=f"{NEW} 成交量放大 2.1 倍（O2），資金動能轉強，符合瓶頸動能建倉條件",
            conclusion="新建倉候選",
            counter_evidence=None,
        ),
        StockInference(
            tickers=list(HELD),
            premise_refs=["O1"],
            logic="其餘持股無個別新事證，美股回檔（O1）幅度有限，維持既有配置",
            conclusion="維持",
            counter_evidence=None,
        ),
    ]
)


def run(client: FakeLLMClient, **overrides):  # noqa: ANN201
    kwargs = {
        "observations": OBSERVATIONS,
        "context": make_context(),
        "universe": load_universe(),
        "strategy": load_strategy(),
    } | overrides
    return infer_market(client, **kwargs)


def test_two_stages_produce_view_and_numbered_inferences() -> None:
    client = FakeLLMClient([VIEW, INFERENCES])
    result = run(client)

    assert result.market_view.posture.target_cash_pct_range == (0.03, 0.08)
    assert [i.inf_id for i in result.inferences] == ["I1", "I2"]
    assert result.inferences[0].conclusion == "新建倉候選"
    assert result.inference_tickers == {"I1": [NEW], "I2": list(HELD)}
    assert len(result.llm_calls) == 2


def test_stage_two_prompt_carries_the_binding_view() -> None:
    client = FakeLLMClient([VIEW, INFERENCES])
    run(client)
    view_prompt, inference_prompt = client.prompts
    assert "主動 AI 供應鏈瓶頸動能" in view_prompt  # strategy
    assert "O1 [us_overnight] SOX -1.8%" in view_prompt  # observations
    assert "net_exposure_intent: hold" in inference_prompt
    assert "within 3% to 8% of NAV" in inference_prompt
    assert f"{NEW} " in inference_prompt  # the universe list


def test_rejected_answer_is_sent_back_once_with_the_problems() -> None:
    bad = VIEW.model_copy(update={"basis_refs": ["O9"]})
    client = FakeLLMClient([bad, VIEW, INFERENCES])
    result = run(client)

    assert result.market_view.basis_refs == ["O1"]
    assert len(result.llm_calls) == 3  # the rejected call counts for agent_metadata
    retry_prompt = client.prompts[1]
    assert "basis_refs cites ['O9']" in retry_prompt
    assert '"O9"' in retry_prompt  # the previous answer is shown


def test_stage_stops_after_its_last_attempt() -> None:
    bad = VIEW.model_copy(update={"cash_pct_min": 0.10, "cash_pct_max": 0.05})
    with pytest.raises(AnswerRejectedError, match="cash_pct_min 0.1 is above") as caught:
        run(FakeLLMClient([bad] * ATTEMPTS))
    assert len(caught.value.calls) == ATTEMPTS


def test_cash_range_must_respect_internal_limits() -> None:
    wide = VIEW.model_copy(update={"cash_pct_min": 0.0, "cash_pct_max": 0.25})
    with pytest.raises(AnswerRejectedError, match=r"must lie within \[0.02, 0.25\]"):
        run(FakeLLMClient([wide] * ATTEMPTS))


def test_day_one_all_cash_requires_increase() -> None:
    day_one = make_context(holdings={}, cash=1_000_000_000, prev_nav=1_000_000_000)
    with pytest.raises(AnswerRejectedError, match="the intent must be increase"):
        run(FakeLLMClient([VIEW] * ATTEMPTS), context=day_one)


def test_every_holding_must_be_covered() -> None:
    partial = InferencesAnswer(inferences=INFERENCES.inferences[:1])
    with pytest.raises(AnswerRejectedError, match="are not covered by any inference"):
        run(FakeLLMClient([VIEW, *[partial] * ATTEMPTS]))


def test_unknown_observation_refs_are_rejected() -> None:
    item = INFERENCES.inferences[0].model_copy(update={"premise_refs": ["O7"]})
    bad = InferencesAnswer(inferences=[item, INFERENCES.inferences[1]])
    with pytest.raises(AnswerRejectedError, match=r"cites \['O7'\]"):
        run(FakeLLMClient([VIEW, *[bad] * ATTEMPTS]))


def test_tickers_are_an_enum_of_the_universe() -> None:
    universe = load_universe()
    schema = json.dumps(inferences_answer_for(universe).model_json_schema())
    assert '"enum": [' in schema and '"2330"' in schema  # what the model is given

    outside = InferencesAnswer(
        inferences=[INFERENCES.inferences[0].model_copy(update={"tickers": ["9999"]})]
    )
    with pytest.raises(AnswerRejectedError, match=r"could not be read.*inferences\.0\.tickers"):
        run(FakeLLMClient([VIEW, *[outside] * ATTEMPTS]))


def test_unreadable_answer_is_asked_again_with_a_note() -> None:
    cut_off = '{"basis_refs": ["O1"], "cash_pct_min": 0.0500000000000000000000'
    client = FakeLLMClient([cut_off, VIEW, INFERENCES])
    result = run(client)
    assert result.market_view.basis_refs == ["O1"]
    assert "at most 4 decimal places" in client.prompts[1]  # a different prompt
    [rejection] = result.rejected
    assert "unreadable" in rejection.answer


# --- Briefing blocks ---------------------------------------------------------------------------


def test_portfolio_text_lists_holdings_by_weight() -> None:
    text = portfolio_text(make_context(), load_universe())
    assert "cash 50,000,000 (5.00%) | 25 holdings" in text
    assert "weight 3.80%" in text


def test_recent_plans_are_read_from_dated_run_folders(tmp_path: Path) -> None:
    plan = load_dplan(TEAM_042)
    for folder in ("2026-10-28", "demo"):
        (tmp_path / folder).mkdir()
    write_dplan(plan, tmp_path / "2026-10-28" / plan.filename)
    write_dplan(plan, tmp_path / "demo" / plan.filename)  # not a date: ignored

    assert recent_plans(date(2026, 10, 28), runs_dir=tmp_path) == []  # only earlier days
    found = recent_plans(date(2026, 10, 29), runs_dir=tmp_path)
    assert len(found) == 1
    text = history_text(found)
    assert text.startswith("2026-10-28: regime neutral")
    assert "TRIM 2330 -> 23.0%" in text
    assert history_text([]) == "None: this is our first trading day."


# --- Rejected answers are kept as evidence -----------------------------------------------------


def test_rejected_answers_are_kept_with_their_problems() -> None:
    bad = VIEW.model_copy(update={"basis_refs": ["O9"]})
    result = run(FakeLLMClient([bad, VIEW, INFERENCES]))
    [rejection] = result.rejected
    assert rejection.stage == "market_view"
    assert rejection.answer["basis_refs"] == ["O9"]
    assert "basis_refs cites ['O9']" in rejection.problems[0]


def test_stage_two_failure_keeps_stage_one_evidence() -> None:
    bad_view = VIEW.model_copy(update={"basis_refs": ["O9"]})
    partial = InferencesAnswer(inferences=INFERENCES.inferences[:1])
    with pytest.raises(AnswerRejectedError) as caught:
        run(FakeLLMClient([bad_view, VIEW, *[partial] * ATTEMPTS]))
    stages = [r.stage for r in caught.value.rejected]
    assert stages == ["market_view"] + ["inferences"] * ATTEMPTS
    assert len(caught.value.calls) == 2 + ATTEMPTS


def test_schema_limits_on_inferences_are_checked() -> None:
    many = InferencesAnswer(inferences=[INFERENCES.inferences[1]] * 61)
    with pytest.raises(AnswerRejectedError, match="61 inferences; at most 60"):
        run(FakeLLMClient([VIEW, *[many] * ATTEMPTS]))
