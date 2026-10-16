"""One command that runs every stage for a trade date and stops at the Validator (CLAUDE.md §4).

    python -m dplan.pipeline --date 2026-10-27 --initial          # day 1: all cash
    python -m dplan.pipeline --date 2026-10-28 --state ledger.json
    python -m dplan.pipeline --date 2026-10-28 --from-stage decision   # re-run from a stage

Every stage reads and writes JSON under runs/<date>/, so any stage can be re-run from the files
of the previous one:

    context    portfolio_context.json   (holdings + T-1 closes)
    (input)    sources.json             (SourceModule, teammate)
    (input)    observations.json        (ObservationModule; written by hand until it exists)
    analysis   market_analysis.json     (MarketInferencer [LLM]) + run.json (run start time)
    decision   decisions.json           (DecisionModule [LLM] + ConstraintChecker + orders)
    assemble   D-Plan_<team>_<date>.json
    (always)   validation.txt           (Validator on the final file)

Nothing is submitted: a human uploads the D-Plan if the Validator passes.
"""

import argparse
import json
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
from dplan.context import (
    CONTEXT_FILENAME,
    ContextError,
    build_context,
    initial_state,
    load_state,
)
from dplan.core.active_share import EtfHoldings, load_etf_holdings
from dplan.core.report import ValidationReport
from dplan.decision import DecisionResult, decide
from dplan.llm import LLMCall, LLMClient, LLMError, make_client
from dplan.market_data import MarketDataError, get_daily_quotes, previous_trading_day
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
from dplan.settings import load_settings
from dplan.validator import validate_file

STAGES = ("context", "analysis", "decision", "assemble")
BENCHMARKS_DIR = REPO_ROOT / "data" / "active_etfs" / "holdings"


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


def load_benchmarks(directory: Path = BENCHMARKS_DIR) -> list[EtfHoldings]:
    """Active ETF top-15 holdings; an empty list (Active Share reported as unchecked) if none."""
    return [load_etf_holdings(p) for p in sorted(directory.glob("*.json"))]


# --- Stages ------------------------------------------------------------------------------------


def run_context(day: date, state_path: Path | None, out_dir: Path) -> PortfolioContext:
    state = load_state(state_path) if state_path else initial_state()
    quotes = get_daily_quotes(previous_trading_day(day), load_universe())
    context = build_context(day, state, quotes)
    (out_dir / CONTEXT_FILENAME).write_text(
        json.dumps(context.model_dump(mode="json"), indent=2), encoding="utf-8"
    )
    return context


def run_analysis(
    client: LLMClient, context: PortfolioContext, universe: Universe, out_dir: Path
) -> MarketAnalysis:
    _write(out_dir / "run.json", RunInfo(started_at=taipei_now()))
    stage: ObservationStage = _read(out_dir / "observations.json", ObservationStage)
    analysis = infer_market(
        client,
        observations=stage.observations,
        context=context,
        universe=universe,
        strategy=load_strategy(),
        recent=recent_plans(context.trade_date, runs_dir=out_dir.parent),
    )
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
    result = decide(
        client,
        analysis=analysis,
        context=context,
        universe=universe,
        strategy=load_strategy(),
        benchmarks=benchmarks,
    )
    _write(out_dir / "decisions.json", result)
    return result


def run_assemble(context: PortfolioContext, team_id: str, out_dir: Path) -> Path:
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
    client: LLMClient,
    team_id: str,
    from_stage: str = "context",
    state_path: Path | None = None,
    runs_dir: Path = RUNS_DIR,
    log: Any = print,
) -> ValidationReport:
    """Run the stages from `from_stage` on, then validate. Errors propagate to the caller."""
    if from_stage not in STAGES:
        raise PipelineError(f"unknown stage {from_stage!r}; choose from {STAGES}")
    todo = STAGES[STAGES.index(from_stage) :]
    out_dir = runs_dir / day.isoformat()
    out_dir.mkdir(parents=True, exist_ok=True)
    universe = load_universe()
    benchmarks = load_benchmarks()

    if "context" in todo:
        context = run_context(day, state_path, out_dir)
    else:
        context = load_portfolio_context(out_dir / CONTEXT_FILENAME)
    cash = context.cash / context.prev_nav
    log(f"[context]  NAV {context.prev_nav:,} | cash {cash:.2%} | {len(context.holdings)} holdings")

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

    plan_path = run_assemble(context, team_id, out_dir)
    log(f"[assemble] {plan_path.relative_to(runs_dir.parent)}")
    report = run_validate(plan_path, context, universe, benchmarks, out_dir)
    log(f"[validate] {report.summary()}")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m dplan.pipeline")
    parser.add_argument("--date", required=True, type=date.fromisoformat, help="trade date T")
    parser.add_argument("--from-stage", default="context", choices=STAGES)
    holdings = parser.add_mutually_exclusive_group()
    holdings.add_argument("--initial", action="store_true", help="day 1: all cash")
    holdings.add_argument("--state", type=Path, help="PortfolioState JSON (holdings after T-1)")
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]

    if args.from_stage == "context" and not (args.initial or args.state):
        parser.error("the context stage needs --initial (day 1) or --state <file>")
    settings = load_settings()
    if git_code_version().endswith("-dirty"):
        print("warning: uncommitted changes; commit before a real run (code_version)")
    try:
        report = run_pipeline(
            args.date,
            client=make_client(settings.llm),
            team_id=settings.team_id,
            from_stage=args.from_stage,
            state_path=args.state,
        )
    except (PipelineError, MarketDataError, ContextError, LLMError, AssemblyError) as e:
        print(f"error: {e}")
        return 2
    if report.clean:
        print("=> passed: a human may upload the D-Plan")
        return 0
    print("=> NOT passed: fix the cause and re-run (see validation.txt)")
    return 2


if __name__ == "__main__":
    sys.exit(main())
