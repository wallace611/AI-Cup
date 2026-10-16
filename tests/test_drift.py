"""Overweight through price drift: counting the days from run history, and forcing the trim."""

from datetime import date
from pathlib import Path

from conftest import HELD, make_context
from dplan.constraints import check_constraints
from dplan.drift import drift_days
from dplan.models import Decision, NoTradeDecision, Posture, load_universe

BIG = HELD[0]
# BIG at 11% (over the 10% cap), the other 24 at 3.5%, cash 5%: NAV 1,000,000,000.
OVER = {BIG: 1_100_000, **{t: 350_000 for t in HELD[1:]}}
NORMAL = {t: 380_000 for t in HELD}


def save_context(runs: Path, day: date, holdings: dict[str, int]) -> None:
    folder = runs / day.isoformat()
    folder.mkdir()
    context = make_context(trade_date=day, holdings=holdings)
    (folder / "portfolio_context.json").write_text(context.model_dump_json(), encoding="utf-8")


# --- Counting ----------------------------------------------------------------------------------


def test_counts_consecutive_closes_over_the_cap(tmp_path: Path) -> None:
    save_context(tmp_path, date(2026, 10, 27), NORMAL)
    save_context(tmp_path, date(2026, 10, 28), OVER)
    save_context(tmp_path, date(2026, 10, 29), OVER)
    save_context(tmp_path, date(2026, 10, 30), OVER)
    assert drift_days(date(2026, 10, 30), runs_dir=tmp_path) == {BIG: 3}
    assert drift_days(date(2026, 10, 28), runs_dir=tmp_path) == {BIG: 1}
    assert drift_days(date(2026, 10, 27), runs_dir=tmp_path) == {}


def test_skips_weekends_and_stops_at_a_day_without_a_run(tmp_path: Path) -> None:
    save_context(tmp_path, date(2026, 10, 29), OVER)  # Thu
    save_context(tmp_path, date(2026, 10, 30), OVER)  # Fri
    save_context(tmp_path, date(2026, 11, 2), OVER)  # Mon: the weekend is not a gap
    assert drift_days(date(2026, 11, 2), runs_dir=tmp_path) == {BIG: 3}


# --- Forcing the trim --------------------------------------------------------------------------


def check(big_target: float | None, days: int):  # noqa: ANN201
    context = make_context(holdings=OVER)
    decisions = []
    if big_target is not None:
        decisions = [Decision(decision_id="D1", ticker=BIG, action="TRIM",
                              target_weight=big_target, inference_refs=["I1"])]  # fmt: skip
    traded = {d.ticker for d in decisions}
    return check_constraints(
        Posture(net_exposure_intent="hold", target_cash_pct_range=(0.03, 0.10)),
        decisions,
        [NoTradeDecision(ticker=t, reason_refs=["I1"]) for t in OVER if t not in traded],
        context=context,
        universe=load_universe(),
        inference_ids={"I1"},
        benchmarks=None,
        drift_days={BIG: days},
    )


def test_third_day_over_the_cap_without_a_trim_is_rejected() -> None:
    [finding] = check(None, days=3).report.by_rule("DRIFT_TRIM")
    assert f"{BIG} has closed above its cap through price drift for 3 trading days" in (
        finding.message
    )


def test_trimming_within_the_cap_clears_it() -> None:
    assert check(0.085, days=3).report.by_rule("DRIFT_TRIM") == []


def test_earlier_days_are_left_to_the_model() -> None:
    assert check(None, days=2).report.by_rule("DRIFT_TRIM") == []
