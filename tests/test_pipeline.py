"""Pipeline: stages read and write runs/<date>/ files, and any stage can be re-run alone."""

import json
from datetime import date
from pathlib import Path

import pytest

from conftest import HELD, NEW, make_context
from dplan import pipeline
from dplan.decision import DecisionAnswer, DecisionItem, NoTradeItem
from dplan.llm.checked import AnswerRejectedError
from dplan.llm.fake import FakeLLMClient
from dplan.market_inferencer import InferencesAnswer, MarketViewAnswer, StockInference
from dplan.models import Observation, load_dplan, load_universe
from dplan.pipeline import ObservationStage, PipelineError, run_context, run_pipeline

DAY = date(2026, 10, 27)
WEAK = HELD[0]

SOURCES = [
    {"source_id": f"S{n}", "authority": "vendor", "url": f"https://example.com/{n}",
     "content_as_of": "2026-10-14T18:00:00+08:00", "raw_text": "internal"}
    for n in (1, 2, 3)
]  # fmt: skip
OBSERVATIONS = [
    Observation(obs_id="O1", source_ref=["S1"], topic="us_overnight",
                statement="SOX -1.8%、NDX -0.9%", values={"SOX_chg_pct": -1.8}),
    Observation(obs_id="O2", source_ref=["S2"], topic="stock_momentum",
                statement=f"{NEW} 近 5 日成交量放大 2.1 倍", values={"volume_ratio_5d": 2.1}),
    Observation(obs_id="O3", source_ref=["S3"], topic="stock_momentum",
                statement=f"{WEAK} 近 20 日相對大盤 -3.2%", values={"alpha_20d_pct": -3.2}),
]  # fmt: skip

VIEW = MarketViewAnswer(
    basis_refs=["O1"], regime="neutral", stance="neutral", net_exposure_intent="hold",
    cash_pct_min=0.03, cash_pct_max=0.08, counter_evidence=None,
    logic="美股半導體隔夜回檔（O1），但未擴散至大盤，判定中性震盪，換股不改總曝險",
)  # fmt: skip
INFERENCES = InferencesAnswer(
    inferences=[
        StockInference(tickers=[NEW], premise_refs=["O2"], conclusion="新建倉候選",
                       counter_evidence=None, logic=f"{NEW} 成交量放大 2.1 倍（O2），動能轉強"),
        StockInference(tickers=[WEAK], premise_refs=["O3"], conclusion="減碼讓出資金",
                       counter_evidence=None, logic=f"{WEAK} 相對大盤 -3.2%（O3），為持股中最弱"),
        StockInference(tickers=list(HELD), premise_refs=["O1"], conclusion="維持",
                       counter_evidence=None, logic="其餘持股無個別新事證，美股回檔（O1）幅度有限"),
    ]
)  # fmt: skip
DECISION = DecisionAnswer(
    decisions=[
        DecisionItem(ticker=WEAK, action="TRIM", target_weight=0.018, inference_refs=["I2"],
                     funding_for=[NEW]),
        DecisionItem(ticker=NEW, action="BUY", target_weight=0.025, inference_refs=["I1"]),
    ],
    no_trade=[NoTradeItem(ticker=t, reason_refs=["I3"]) for t in HELD[1:]],
)  # fmt: skip


@pytest.fixture
def runs(tmp_path: Path) -> Path:
    """runs/2026-10-27/ with the inputs a real day starts from (context, sources, observations)."""
    day_dir = tmp_path / DAY.isoformat()
    day_dir.mkdir()
    context = make_context(trade_date=DAY)
    (day_dir / "portfolio_context.json").write_text(context.model_dump_json(), encoding="utf-8")
    (day_dir / "sources.json").write_text(json.dumps(SOURCES), encoding="utf-8")
    stage = ObservationStage(observations=OBSERVATIONS)
    (day_dir / "observations.json").write_text(stage.model_dump_json(), encoding="utf-8")
    return tmp_path


def run(runs: Path, client: FakeLLMClient, from_stage: str):  # noqa: ANN201
    return run_pipeline(
        DAY, engine="llm", client=client, team_id="TEAM_TEST", from_stage=from_stage,
        runs_dir=runs,
        log=lambda _: None,
    )  # fmt: skip


def test_full_run_writes_every_stage_and_a_valid_plan(runs: Path) -> None:
    report = run(runs, FakeLLMClient([VIEW, INFERENCES, DECISION]), "analysis")
    assert report.clean, report.summary()

    day_dir = runs / DAY.isoformat()
    for name in ("run.json", "market_analysis.json", "decisions.json", "validation.txt"):
        assert (day_dir / name).is_file(), name
    plan = load_dplan(day_dir / "D-Plan_TEAM_TEST_2026-10-27.json")
    assert [(o.side, o.ticker) for o in plan.orders] == [("SELL", WEAK), ("BUY", NEW)]
    assert "raw_text" not in plan.sources[0]
    assert plan.agent_metadata.input_tokens is not None  # summed over the 3 LLM calls


def test_decision_stage_reruns_from_the_saved_analysis(runs: Path) -> None:
    run(runs, FakeLLMClient([VIEW, INFERENCES, DECISION]), "analysis")
    client = FakeLLMClient([DECISION])  # only the decision call is made again
    assert run(runs, client, "decision").clean
    assert len(client.prompts) == 1


def test_assemble_stage_needs_no_llm(runs: Path) -> None:
    run(runs, FakeLLMClient([VIEW, INFERENCES, DECISION]), "analysis")
    assert run(runs, FakeLLMClient([]), "assemble").clean


def test_missing_input_file_is_a_clear_error(runs: Path) -> None:
    (runs / DAY.isoformat() / "observations.json").unlink()
    with pytest.raises(PipelineError, match="observations.json"):
        run(runs, FakeLLMClient([VIEW]), "analysis")


def test_later_stage_without_earlier_output_is_an_error(runs: Path) -> None:
    with pytest.raises(PipelineError, match="market_analysis.json: run the earlier stage"):
        run(runs, FakeLLMClient([DECISION]), "decision")


def test_redone_answers_are_kept_in_the_stage_file(runs: Path) -> None:
    missing_one = DECISION.model_copy(update={"no_trade": DECISION.no_trade[1:]})
    assert run(runs, FakeLLMClient([VIEW, INFERENCES, missing_one, DECISION]), "analysis").clean
    saved = json.loads((runs / DAY.isoformat() / "decisions.json").read_text(encoding="utf-8"))
    [rejection] = saved["rejected"]
    assert any("[COVERAGE]" in p for p in rejection["problems"])


def test_a_stage_that_gives_up_leaves_its_rejected_answers(runs: Path) -> None:
    greedy = DECISION.model_copy(
        update={"decisions": [DECISION.decisions[0], DECISION.decisions[1].model_copy(
            update={"target_weight": 0.12})]}
    )  # fmt: skip
    with pytest.raises(AnswerRejectedError):
        run(runs, FakeLLMClient([VIEW, INFERENCES, greedy, greedy, greedy, greedy]), "analysis")
    path = runs / DAY.isoformat() / "decision_rejected.json"
    assert len(json.loads(path.read_text(encoding="utf-8"))) == 4


# --- The DataPack copy -------------------------------------------------------------------------


def test_datapack_is_copied_into_the_run_folder(
    runs: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipeline, "prepare_context", lambda *_, **__: (make_context(), []))
    downloads = tmp_path_factory.mktemp("downloads") / "datapack.json"
    downloads.write_text('{"from": "the backend"}', encoding="utf-8")
    day_dir = runs / DAY.isoformat()

    run_context(DAY, downloads, "TEAM_TEST", load_universe(), day_dir, log=lambda _: None)
    assert (day_dir / "datapack.json").read_text(encoding="utf-8") == '{"from": "the backend"}'

    # Passing that copy itself (e.g. to re-run the day) must not fail on copying onto itself.
    run_context(DAY, day_dir / "datapack.json", "TEAM_TEST", load_universe(), day_dir, log=print)
    assert (day_dir / "datapack.json").read_text(encoding="utf-8") == '{"from": "the backend"}'
