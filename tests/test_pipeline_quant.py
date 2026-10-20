"""The quant engine end to end on the real TEJ export: an all-cash day builds a plan that the
Validator accepts, and the reasoning stage re-runs alone with the same result."""

import json
from datetime import date
from pathlib import Path

import pytest

from dplan.context import CONTEXT_FILENAME, build_context, initial_state
from dplan.market_data import DailyQuotes, quotes_path
from dplan.models import load_dplan
from dplan.pipeline import run_pipeline
from dplan.quant.data import ADJUSTED, TEJ_DIR
from dplan.quant.day import load_quant_plan

DAY = date(2026, 9, 30)  # priced at the 09-29 closes
pytestmark = pytest.mark.skipif(
    not (TEJ_DIR / ADJUSTED).exists() or not quotes_path(date(2026, 9, 29)).exists(),
    reason="needs the TEJ export in data/tej and the cached 2026-09-29 quotes",
)


def start(runs: Path) -> None:
    """runs/<DAY>/portfolio_context.json for an all-cash book (what the context stage writes)."""
    quotes = DailyQuotes.model_validate_json(quotes_path(date(2026, 9, 29)).read_text("utf-8"))
    context = build_context(DAY, initial_state(), quotes)
    (runs / DAY.isoformat()).mkdir(parents=True)
    (runs / DAY.isoformat() / CONTEXT_FILENAME).write_text(
        json.dumps(context.model_dump(mode="json")), encoding="utf-8"
    )


def run(runs: Path, from_stage: str):  # noqa: ANN201
    return run_pipeline(
        DAY,
        team_id="TEAM_TEST",
        engine="quant",
        from_stage=from_stage,
        runs_dir=runs,
        log=lambda _: None,
    )


def test_all_cash_day_builds_a_valid_plan(tmp_path: Path) -> None:
    start(tmp_path)
    assert run(tmp_path, "quant").clean
    day = tmp_path / DAY.isoformat()
    plan = load_dplan(day / f"D-Plan_TEAM_TEST_{DAY}.json")
    assert 20 <= len(plan.decisions) <= 30 and not plan.no_trade_decisions
    assert {d.action for d in plan.decisions} == {"BUY"}
    assert plan.agent_metadata.model_provider == "other"
    assert (day / "quant" / "next_swap_state.json").is_file()

    # The reasoning stage alone, from the saved quant plan, gives the same decisions.
    assert run(tmp_path, "reasoning").clean
    again = load_dplan(day / f"D-Plan_TEAM_TEST_{DAY}.json")
    assert again.decisions == plan.decisions and again.orders == plan.orders


def test_first_day_ignores_earlier_dry_run_states(tmp_path: Path) -> None:
    start(tmp_path)
    assert run(tmp_path, "quant").clean  # a "dry run" on 09-30 leaves states behind
    later = date(2026, 10, 1)
    quotes = DailyQuotes.model_validate_json(quotes_path(date(2026, 9, 30)).read_text("utf-8"))
    (tmp_path / later.isoformat()).mkdir()
    (tmp_path / later.isoformat() / CONTEXT_FILENAME).write_text(
        json.dumps(build_context(later, initial_state(), quotes).model_dump(mode="json")), "utf-8"
    )
    notes: list[str] = []
    run_pipeline(later, team_id="TEAM_TEST", engine="quant", from_stage="quant",
                 runs_dir=tmp_path, log=notes.append)  # fmt: skip
    plan = load_quant_plan(tmp_path / later.isoformat() / "quant" / "quant_plan.json")
    assert plan.mode == "INITIAL_BUILD"  # all cash, no settlement date: still the first day
    assert any("ignored the states of 2026-09-29" in n for n in notes)
