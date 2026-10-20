"""One command that runs every stage for a trade date and stops at the Validator (CLAUDE.md §4).

    python -m dplan.pipeline --date 2026-10-28 --datapack datapack.json   # a competition day
    python -m dplan.pipeline --date 2026-10-15 --initial                  # dry run: all cash
    python -m dplan.pipeline --date 2026-10-28 --from-stage reasoning     # re-run from a stage

Every stage reads and writes JSON under runs/<date>/, so any stage can be re-run from the files
of the previous one. Three engines share the context, assemble and validate stages:

agent (default): the quant models plan, an LLM reviews the plan stock by stock

    context    as below
    quant      as below
    (input)    observations.json + sources.json   news facts (optional; teammates)
    review     review.json (the LLM's choices and texts, calls, rejected answers),
               review/ (the plan made with the choices, its outputs, next_review_state.json)
    reasoning  reasoning.json, from the reviewed plan and the LLM's texts
    assemble, validate as below

quant: the quant models decide, all in code; the fallback when the review fails technically

    context    datapack.json (copy) + portfolio_context.json (holdings + T-1 closes)
    quant      quant/ (every module's output, tomorrow's states) + quant_plan.json + run.json
    reasoning  reasoning.json           (sources, observations, market_view, inferences,
                                         decisions, orders, ConstraintChecker report)
    assemble   D-Plan_<team>_<date>.json
    (always)   validation.txt           (Validator on the final file)

llm: the pure-LLM version, kept for the news layer to build on

    context    as above
    (input)    sources.json             (SourceModule, teammate)
    (input)    observations.json        (ObservationModule; written by hand until it exists)
    analysis   market_analysis.json     (MarketInferencer [LLM]) + run.json (run start time)
    decision   decisions.json           (DecisionModule [LLM] + ConstraintChecker + orders)
    assemble, validate as above

In the llm engine each stage file also lists the answers the model had to redo (`rejected`);
when a stage gives up, they go to analysis_rejected.json / decision_rejected.json instead.

Nothing is submitted: a human uploads the D-Plan if the Validator passes.
"""

import argparse
import json
import shutil
import sys
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from dplan.assembler import (
    AssemblyError,
    StageOutputs,
    assemble,
    build_metadata,
    git_code_version,
    taipei_now,
)
from dplan.briefing import load_strategy, recent_plans
from dplan.context import CONTEXT_FILENAME, ContextError, prepare_context
from dplan.core.active_share import EtfHoldings, load_etf_holdings
from dplan.core.report import ValidationReport
from dplan.datapack import DataPack, DataPackError, load_datapack
from dplan.decision import DecisionResult, decide
from dplan.drift import drift_days
from dplan.etf_holdings import download_holdings, etf_codes, oldest_as_of
from dplan.llm import LLMCall, LLMClient, LLMError, make_client
from dplan.llm.checked import AnswerRejectedError
from dplan.market_data import DailyQuotes, MarketDataError, quotes_path
from dplan.market_inferencer import MarketAnalysis, infer_market
from dplan.models import (
    Observation,
    PortfolioContext,
    Universe,
    load_portfolio_context,
    load_universe,
    write_dplan,
)
from dplan.paths import REPO_ROOT, RUNS_DIR
from dplan.quant.config import load_review_config
from dplan.quant.data import TEJ_DIR
from dplan.quant.day import (
    PLAN_FILENAME,
    QUANT_DIR,
    QUANT_ERRORS,
    QuantPlan,
    all_cash_pack,
    prepare_day,
    run_quant,
    write_day,
)
from dplan.quant.reasoning import Reasoning, build_reasoning, quant_observations
from dplan.quant.review import REVIEW_DIR, next_review_state
from dplan.quant.review import STATE_FILENAME as REVIEW_STATE_FILENAME
from dplan.quant.state import save_state
from dplan.review import ReviewResult, review_plan
from dplan.settings import load_settings
from dplan.validator import validate_file

ENGINES = {
    "agent": ("context", "quant", "review", "reasoning", "assemble"),
    "quant": ("context", "quant", "reasoning", "assemble"),
    "llm": ("context", "analysis", "decision", "assemble"),
}
STAGES = ("context", "quant", "review", "reasoning", "analysis", "decision", "assemble")
QUANT_MODEL = "dplan-quant-EXCEL106"  # agent_metadata.model_version of a plan without LLM calls
BENCHMARKS_DIR = REPO_ROOT / "data" / "active_etfs"


class PipelineError(Exception):
    """A stage cannot run: a missing input file or inconsistent files."""


class ObservationStage(BaseModel):
    """runs/<date>/observations.json"""

    model_config = ConfigDict(extra="forbid")

    observations: list[Observation]
    llm_calls: list[LLMCall] = []


class RunInfo(BaseModel):
    """runs/<date>/run.json: when the agent's run started (for agent_metadata)."""

    started_at: datetime


# --- File helpers ------------------------------------------------------------------------------


def _write(path: Path, model: BaseModel) -> None:
    path.write_text(model.model_dump_json(indent=2), encoding="utf-8")


def _read(path: Path, model: type[BaseModel]) -> Any:
    if not path.is_file():
        raise PipelineError(f"missing {path}: run the earlier stage first")
    return model.model_validate_json(path.read_text(encoding="utf-8"))


def _read_sources(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise PipelineError(f"missing {path}: the SourceModule writes it")
    sources = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(sources, list):
        raise PipelineError(f"{path} must hold a JSON list of sources")
    return sources


def _save_rejections(path: Path, error: AnswerRejectedError) -> None:
    """When a stage gives up, keep every rejected answer and its problems for review."""
    path.write_text(
        json.dumps([r.model_dump() for r in error.rejected], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def load_benchmarks(directory: Path = BENCHMARKS_DIR) -> list[EtfHoldings]:
    """Active ETF holdings (<code>_<as_of>.json, the newest file per ETF, whatever the trade
    date: no history is available, see dplan.etf_holdings); an empty list (Active Share
    reported as unchecked) if none."""
    newest: dict[str, Path] = {}
    for path in sorted(directory.glob("[0-9]*_*.json")):  # sorted: later dates win
        newest[path.stem.split("_")[0]] = path
    return [load_etf_holdings(p) for p in newest.values()]


# --- Stages ------------------------------------------------------------------------------------


def run_context(
    day: date,
    datapack: Path | None,
    team_id: str,
    universe: Universe,
    out_dir: Path,
    log: Any,
    allow_unlisted: bool = False,
) -> PortfolioContext:
    context, notes = prepare_context(
        day, datapack=datapack, team_id=team_id, universe=universe, allow_unlisted=allow_unlisted
    )
    if datapack is not None:  # keep the exact input of the run as evidence
        copy = out_dir / "datapack.json"
        if not (copy.exists() and copy.samefile(datapack)):  # it may already be that copy
            shutil.copyfile(datapack, copy)
    (out_dir / CONTEXT_FILENAME).write_text(
        json.dumps(context.model_dump(mode="json"), indent=2), encoding="utf-8"
    )
    for note in notes:
        log(f"[context]  NOTE {note}")
    return context


def run_analysis(
    client: LLMClient, context: PortfolioContext, universe: Universe, out_dir: Path
) -> MarketAnalysis:
    _write(out_dir / "run.json", RunInfo(started_at=taipei_now()))
    stage: ObservationStage = _read(out_dir / "observations.json", ObservationStage)
    try:
        analysis = infer_market(
            client,
            observations=stage.observations,
            context=context,
            universe=universe,
            strategy=load_strategy(),
            recent=recent_plans(context.trade_date, runs_dir=out_dir.parent),
        )
    except AnswerRejectedError as e:
        _save_rejections(out_dir / "analysis_rejected.json", e)
        raise
    _write(out_dir / "market_analysis.json", analysis)
    return analysis


def run_decision(
    client: LLMClient,
    context: PortfolioContext,
    universe: Universe,
    benchmarks: Sequence[EtfHoldings],
    out_dir: Path,
) -> DecisionResult:
    analysis: MarketAnalysis = _read(out_dir / "market_analysis.json", MarketAnalysis)
    try:
        result = decide(
            client,
            analysis=analysis,
            context=context,
            universe=universe,
            strategy=load_strategy(),
            benchmarks=benchmarks,
            drift_days=drift_days(context.trade_date, runs_dir=out_dir.parent),
        )
    except AnswerRejectedError as e:
        _save_rejections(out_dir / "decision_rejected.json", e)
        raise
    _write(out_dir / "decisions.json", result)
    return result


def run_quant_stage(
    context: PortfolioContext,
    team_id: str,
    universe: Universe,
    benchmarks: Sequence[EtfHoldings],
    out_dir: Path,
    tej_dir: Path,
) -> QuantPlan:
    _write(out_dir / "run.json", RunInfo(started_at=taipei_now()))
    plan = run_quant(
        context, _stage_pack(context, team_id, out_dir), team_id=team_id,
        runs_dir=out_dir.parent, universe=universe, benchmarks=benchmarks, tej_dir=tej_dir,
    )  # fmt: skip
    if not plan.ready:
        raise PipelineError(
            "the quant plan does not pass (see quant/quant_plan.json): "
            + "; ".join(plan.problems + plan.findings)
        )
    return plan


def _stage_pack(context: PortfolioContext, team_id: str, out_dir: Path) -> DataPack:
    """The day's DataPack copy (or an all-cash one for a dry run), matching the context."""
    copy = out_dir / "datapack.json"
    pack = load_datapack(copy) if copy.is_file() else all_cash_pack(context, team_id)
    held = {h.code: h.shares for h in pack.holdings or [] if h.shares > 0}
    if held != context.holdings:
        raise PipelineError(f"{copy} does not match {CONTEXT_FILENAME}: re-run the context stage")
    return pack


def _read_news(out_dir: Path) -> tuple[list[Observation], list[dict[str, Any]], list[LLMCall]]:
    """The news facts, their sources and the calls that extracted them; none without a file."""
    path = out_dir / "observations.json"
    if not path.is_file():
        return [], [], []
    stage: ObservationStage = _read(path, ObservationStage)
    return stage.observations, _read_sources(out_dir / "sources.json"), stage.llm_calls


def run_review(
    client: LLMClient,
    context: PortfolioContext,
    team_id: str,
    universe: Universe,
    benchmarks: Sequence[EtfHoldings],
    out_dir: Path,
    tej_dir: Path,
) -> ReviewResult:
    base: QuantPlan = _read(out_dir / QUANT_DIR / PLAN_FILENAME, QuantPlan)
    day = prepare_day(
        context, _stage_pack(context, team_id, out_dir), team_id=team_id,
        runs_dir=out_dir.parent, universe=universe, benchmarks=benchmarks, tej_dir=tej_dir,
    )  # fmt: skip
    news, _, _ = _read_news(out_dir)
    cfg = load_review_config()
    try:
        result, planned = review_plan(
            client, day, base, observations=quant_observations(base, universe), news=news,
            strategy=load_strategy(), cfg=cfg,
        )  # fmt: skip
    except AnswerRejectedError as e:
        _save_rejections(out_dir / "review_rejected.json", e)
        raise
    # The reviewed plan keeps the facts of every stock the model saw, so its citations resolve.
    stocks = {**base.stocks, **planned.plan.stocks}
    planned.plan = planned.plan.model_copy(update={"stocks": stocks})
    write_day(day, planned, out_dir / REVIEW_DIR)
    state = next_review_state(base, result.choices, team_id=team_id, cfg=cfg)
    save_state(state, out_dir / REVIEW_DIR / REVIEW_STATE_FILENAME)
    _write(out_dir / "review.json", result)
    return result


def run_reasoning(
    context: PortfolioContext,
    universe: Universe,
    benchmarks: Sequence[EtfHoldings],
    out_dir: Path,
    engine: str,
) -> Reasoning:
    written, news, news_sources = None, [], []
    if engine == "agent":
        plan: QuantPlan = _read(out_dir / REVIEW_DIR / PLAN_FILENAME, QuantPlan)
        written = _read(out_dir / "review.json", ReviewResult).written
        news, news_sources, _ = _read_news(out_dir)
    else:
        plan = _read(out_dir / QUANT_DIR / PLAN_FILENAME, QuantPlan)
    quotes: DailyQuotes = _read(quotes_path(plan.as_of), DailyQuotes)
    reasoning = build_reasoning(
        plan, context, quotes, universe, benchmarks=benchmarks,
        drift_days=drift_days(context.trade_date, runs_dir=out_dir.parent),
        written=written, news_observations=news, news_sources=news_sources,
    )  # fmt: skip
    _write(out_dir / "reasoning.json", reasoning)
    if not reasoning.constraints.passed:
        raise PipelineError(
            "the D-Plan layers fail the ConstraintChecker (see reasoning.json):\n"
            + reasoning.constraints.feedback()
        )
    return reasoning


def run_assemble(context: PortfolioContext, team_id: str, out_dir: Path, engine: str) -> Path:
    if engine in ("agent", "quant"):
        reasoning: Reasoning = _read(out_dir / "reasoning.json", Reasoning)
        run: RunInfo = _read(out_dir / "run.json", RunInfo)
        proposal = reasoning.constraints.proposal
        calls: list[LLMCall] = []
        if engine == "agent":
            calls = _read(out_dir / "review.json", ReviewResult).llm_calls + _read_news(out_dir)[2]
        metadata = build_metadata(
            calls,
            run_started_at=run.started_at,
            run_completed_at=taipei_now(),
            code_version=git_code_version(),
            no_llm_model=QUANT_MODEL,
        )
        outputs = StageOutputs(
            sources=reasoning.sources,
            observations=reasoning.observations,
            market_view=reasoning.market_view,
            inferences=reasoning.inferences,
            decisions=proposal.decisions,
            no_trade_decisions=proposal.no_trade_decisions,
            orders=proposal.orders,
        )
        plan = assemble(
            outputs, team_id=team_id, trade_date=context.trade_date.isoformat(), metadata=metadata
        )
        path = out_dir / plan.filename
        write_dplan(plan, path)
        return path

    stage: ObservationStage = _read(out_dir / "observations.json", ObservationStage)
    analysis: MarketAnalysis = _read(out_dir / "market_analysis.json", MarketAnalysis)
    decision: DecisionResult = _read(out_dir / "decisions.json", DecisionResult)
    run: RunInfo = _read(out_dir / "run.json", RunInfo)
    proposal = decision.constraints.proposal

    metadata = build_metadata(
        [*stage.llm_calls, *analysis.llm_calls, *decision.llm_calls],
        run_started_at=run.started_at,
        run_completed_at=taipei_now(),
        code_version=git_code_version(),
    )
    plan = assemble(
        StageOutputs(
            sources=_read_sources(out_dir / "sources.json"),
            observations=stage.observations,
            market_view=analysis.market_view,
            inferences=analysis.inferences,
            decisions=proposal.decisions,
            no_trade_decisions=proposal.no_trade_decisions,
            orders=proposal.orders,
        ),
        team_id=team_id,
        trade_date=context.trade_date.isoformat(),
        metadata=metadata,
    )
    path = out_dir / plan.filename
    write_dplan(plan, path)
    return path


def run_validate(
    plan_path: Path,
    context: PortfolioContext,
    universe: Universe,
    benchmarks: Sequence[EtfHoldings],
    out_dir: Path,
) -> ValidationReport:
    report = validate_file(plan_path, context=context, universe=universe, benchmarks=benchmarks)
    (out_dir / "validation.txt").write_text(report.summary() + "\n", encoding="utf-8")
    return report


def run_pipeline(
    day: date,
    *,
    team_id: str,
    engine: str = "agent",
    client: LLMClient | None = None,
    from_stage: str = "context",
    datapack: Path | None = None,
    runs_dir: Path = RUNS_DIR,
    log: Any = print,
    allow_unlisted: bool = False,
    tej_dir: Path = TEJ_DIR,
) -> ValidationReport:
    """Run the engine's stages from `from_stage` on, then validate. Errors propagate.

    `client` is needed by the llm engine only. `allow_unlisted` is for dry runs of past dates
    only: universe stocks missing from the exchange data are skipped with a warning instead of
    stopping the run (dplan.market_data). The competition CLI never sets it.
    """
    if engine not in ENGINES:
        raise PipelineError(f"unknown engine {engine!r}; choose from {sorted(ENGINES)}")
    stages = ENGINES[engine]
    if from_stage not in stages:
        raise PipelineError(f"the {engine} engine has no stage {from_stage!r}: {stages}")
    if engine in ("agent", "llm") and client is None:
        raise PipelineError(f"the {engine} engine needs an LLM client")
    todo = stages[stages.index(from_stage) :]
    out_dir = runs_dir / day.isoformat()
    out_dir.mkdir(parents=True, exist_ok=True)
    universe = load_universe()

    if "context" in todo:
        context = run_context(day, datapack, team_id, universe, out_dir, log, allow_unlisted)
        _, failed = download_holdings(etf_codes(), BENCHMARKS_DIR)
        for code, error in failed.items():
            log(f"[etf]      WARNING {code} holdings not updated, using older data: {error}")
    else:
        context = load_portfolio_context(out_dir / CONTEXT_FILENAME)
    benchmarks = load_benchmarks()
    log(f"[etf]      {len(benchmarks)} active ETFs, oldest as of {oldest_as_of(benchmarks)}")
    cash = context.cash / context.prev_nav
    log(f"[context]  NAV {context.prev_nav:,} | cash {cash:.2%} | {len(context.holdings)} holdings")

    if "quant" in todo:
        plan = run_quant_stage(context, team_id, universe, benchmarks, out_dir, tej_dir)
        log(
            f"[quant]    {plan.mode} | {len(plan.rows)} trades | {plan.holdings_after} holdings, "
            f"cash {plan.cash_after:.2%}, intent {plan.intent}"
        )
        for note in plan.notes + plan.advisories:
            log(f"[quant]    NOTE {note}")

    if "review" in todo:
        review = run_review(client, context, team_id, universe, benchmarks, out_dir, tej_dir)
        changed = {c: x for c, x in review.choices.items() if x not in ("follow", "keep")}
        log(
            f"[review]   {len(review.choices)} stocks, changed {changed or 'none'} | "
            f"{len(review.llm_calls)} LLM call(s), {len(review.rejected)} rejected"
        )

    if "reasoning" in todo:
        reasoning = run_reasoning(context, universe, benchmarks, out_dir, engine)
        p = reasoning.constraints.proposal
        view = reasoning.market_view
        log(
            f"[reason]   {view.regime} / {view.stance} / {view.posture.net_exposure_intent} cash "
            f"{view.posture.target_cash_pct_range} | {len(p.decisions)} decisions, "
            f"{len(p.orders)} orders, {len(p.no_trade_decisions)} no_trade"
        )

    if "analysis" in todo:
        analysis = run_analysis(client, context, universe, out_dir)
        view, posture = analysis.market_view, analysis.market_view.posture
        log(
            f"[analysis] {view.regime} / {view.stance} / {posture.net_exposure_intent} "
            f"cash {posture.target_cash_pct_range} | {len(analysis.inferences)} inferences"
        )

    if "decision" in todo:
        result = run_decision(client, context, universe, benchmarks, out_dir)
        p = result.constraints.proposal
        log(
            f"[decision] {len(p.decisions)} decisions, {len(p.orders)} orders, "
            f"{len(p.no_trade_decisions)} no_trade | {len(result.llm_calls)} LLM call(s)"
        )

    plan_path = run_assemble(context, team_id, out_dir, engine)
    log(f"[assemble] {plan_path.relative_to(runs_dir.parent)}")
    report = run_validate(plan_path, context, universe, benchmarks, out_dir)
    log(f"[validate] {report.summary()}")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m dplan.pipeline")
    parser.add_argument("--date", required=True, type=date.fromisoformat, help="trade date T")
    parser.add_argument("--engine", default="agent", choices=sorted(ENGINES))
    parser.add_argument(
        "--runs-dir", type=Path, default=RUNS_DIR,
        help="where runs/<date>/ goes; dry runs use another folder, e.g. runs/dryrun",
    )  # fmt: skip
    parser.add_argument("--from-stage", default="context", choices=STAGES)
    holdings = parser.add_mutually_exclusive_group()
    holdings.add_argument("--datapack", type=Path, help="the DataPack downloaded from the backend")
    holdings.add_argument("--initial", action="store_true", help="dry run: all cash")
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]

    if args.from_stage == "context" and not (args.initial or args.datapack):
        parser.error("the context stage needs --datapack <file> (or --initial for a dry run)")
    settings = load_settings()
    if git_code_version().endswith("-dirty"):
        print("warning: uncommitted changes; commit before a real run (code_version)")
    try:
        report = run_pipeline(
            args.date,
            engine=args.engine,
            client=make_client(settings.llm) if args.engine != "quant" else None,
            team_id=settings.team_id,
            from_stage=args.from_stage,
            datapack=args.datapack,
            runs_dir=args.runs_dir,
        )
    except (
        PipelineError,
        MarketDataError,
        ContextError,
        DataPackError,
        LLMError,
        AssemblyError,
        *QUANT_ERRORS,
    ) as e:
        print(f"error: {e}")
        return 2
    if report.clean:
        print("=> passed: a human may upload the D-Plan")
        return 0
    print("=> NOT passed: fix the cause and re-run (see validation.txt)")
    return 2


if __name__ == "__main__":
    sys.exit(main())
