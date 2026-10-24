"""The review stage on the real TEJ export: the model's choices change the plan only through
SWAP, bad answers go back with the reason, and the agent engine ends in a valid D-Plan."""

import json
from datetime import date
from pathlib import Path

import pytest

from dplan.context import CONTEXT_FILENAME, build_context, initial_state
from dplan.llm.checked import AnswerRejectedError
from dplan.llm.fake import FakeLLMClient
from dplan.market_data import DailyQuotes, quotes_path
from dplan.models import load_dplan, load_universe
from dplan.pipeline import load_benchmarks, run_pipeline
from dplan.quant.config import load_review_config
from dplan.quant.data import ADJUSTED, TEJ_DIR
from dplan.quant.day import PLAN_FILENAME, QUANT_DIR, all_cash_pack, load_quant_plan, prepare_day
from dplan.quant.reasoning import quant_observations, stock_obs_id
from dplan.quant.review import options, review_codes
from dplan.review import MarketAnswer, ReviewAnswer, StockAnswer, review_plan, stocks_text

DAY = date(2026, 9, 30)  # all cash, priced at the 09-29 closes: the initial build
UNIVERSE = load_universe()
CFG = load_review_config()
pytestmark = pytest.mark.skipif(
    not (TEJ_DIR / ADJUSTED).exists() or not quotes_path(date(2026, 9, 29)).exists(),
    reason="needs the TEJ export in data/tej and the cached 2026-09-29 quotes",
)


def answer(plan, choices: dict[str, str] | None = None) -> ReviewAnswer:  # noqa: ANN001
    """Follow / keep everything except `choices`."""
    choices = choices or {}
    market = MarketAnswer(
        basis_refs=["O501"], regime="neutral", stance="aggressive", counter_evidence=None,
        logic="研究池過半站上 20 日均線，族群輪動集中在半導體設備，依量化計畫建倉。",
    )  # fmt: skip
    stocks = [
        StockAnswer(
            ticker=c, choice=choices.get(c, options(c, plan, CFG)[0]),
            premise_refs=[stock_obs_id(c, UNIVERSE)], counter_evidence=None,
            logic=f"{c} 的量化總分與族群輪動支持計畫中的配置，依計畫執行。",
        )
        for c in review_codes(plan)
    ]  # fmt: skip
    return ReviewAnswer(market=market, stocks=stocks)


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """runs/<DAY>/ after the context and quant stages of an all-cash day (once per module)."""
    tmp_path = tmp_path_factory.mktemp("runs")
    quotes = DailyQuotes.model_validate_json(quotes_path(date(2026, 9, 29)).read_text("utf-8"))
    (tmp_path / DAY.isoformat()).mkdir()
    (tmp_path / DAY.isoformat() / CONTEXT_FILENAME).write_text(
        json.dumps(build_context(DAY, initial_state(), quotes).model_dump(mode="json")), "utf-8"
    )
    run_pipeline(DAY, team_id="T", engine="quant", from_stage="quant", runs_dir=tmp_path,
                 log=lambda _: None)  # fmt: skip
    return tmp_path


@pytest.fixture(scope="module")
def day(runs: Path):  # noqa: ANN201
    """The quant stage's plan, and the day prepared for planning again (BUY..SELL run once)."""
    base = load_quant_plan(runs / DAY.isoformat() / QUANT_DIR / PLAN_FILENAME)
    quotes = DailyQuotes.model_validate_json(quotes_path(date(2026, 9, 29)).read_text("utf-8"))
    context = build_context(DAY, initial_state(), quotes)
    prepared = prepare_day(context, all_cash_pack(context, "T"), team_id="T", runs_dir=runs,
                           universe=UNIVERSE, benchmarks=load_benchmarks())  # fmt: skip
    return base, prepared


def review(day, client: FakeLLMClient):  # noqa: ANN001, ANN201
    base, prepared = day
    return review_plan(
        client, prepared, base, observations=quant_observations(base, UNIVERSE), news=[],
        strategy={"name": "x", "theme": "x", "philosophy": "x", "factors": ["x"],
                  "risk_off_behavior": ["x"]}, cfg=CFG,
    )  # fmt: skip


def test_a_skipped_buy_is_replaced_and_the_plan_still_passes(day) -> None:  # noqa: ANN001
    base = day[0]
    skipped = base.rows[0].code
    result, planned = review(day, FakeLLMClient([answer(base, {skipped: "skip"})]))
    codes = {r.code for r in planned.plan.rows}
    assert skipped not in codes and len(codes) == len(base.rows)  # another stock took its place
    assert planned.plan.ready and result.overrides.exclude == [skipped]
    assert result.written.stocks[skipped].conclusion == "今日不買"


def test_a_choice_that_is_not_allowed_goes_back_with_the_reason(day) -> None:  # noqa: ANN001
    base = day[0]
    bad = answer(base, {base.rows[0].code: "delay"})  # a buy cannot be delayed
    client = FakeLLMClient([bad, answer(base)])
    result, _ = review(day, client)
    assert len(result.rejected) == 1 and "not allowed" in result.rejected[0].problems[0]
    assert "Your previous answer was rejected" in client.prompts[1]


def test_too_many_changes_are_refused(day) -> None:  # noqa: ANN001
    six = {r.code: "skip" for r in day[0].rows[:6]}  # max_changes is 5
    with pytest.raises(AnswerRejectedError, match="at most 5"):
        review(day, FakeLLMClient([answer(day[0], six)] * 3))


def test_agent_engine_ends_in_a_valid_dplan(runs: Path) -> None:
    base = load_quant_plan(runs / DAY.isoformat() / QUANT_DIR / PLAN_FILENAME)
    client = FakeLLMClient([answer(base, {base.rows[1].code: "more"})])
    report = run_pipeline(DAY, team_id="T", client=client, from_stage="review", runs_dir=runs,
                          log=lambda _: None)  # fmt: skip
    assert report.clean, report.summary()
    day = runs / DAY.isoformat()
    plan = load_dplan(day / f"D-Plan_T_{DAY}.json")
    meta = plan.agent_metadata
    assert meta.model_version == "fake" and meta.input_tokens  # the review's model is reported
    assert "依量化計畫建倉" in plan.market_view.logic  # the model's text, not the template
    assert (day / "review" / "next_review_state.json").is_file()


def test_the_news_naming_a_stock_is_shown_with_it(day) -> None:  # noqa: ANN001
    base = day[0]
    first, second = base.rows[0].code, base.rows[1].code
    text = stocks_text(base, UNIVERSE, CFG, {first: ["O3", "O7"]})
    blocks = {b.removeprefix("- ").split()[0]: b for b in text.split("\n- ")}
    assert "news naming it: O3, O7" in blocks[first]
    assert "news naming it" not in blocks[second]
