"""SELL module: the three exit paths, the exit intent (confirmation, recovery, unknown days),
position changes, odd lots, exit confirmation and the combined sell plan."""

import pandas as pd
import pytest
from test_quant_buy import AS_OF, TRADE, synthetic
from test_quant_hold import hold, make_pack

from dplan.quant.config import load_sell_config, load_trim_config
from dplan.quant.sell import (
    EXIT_CANCELLED,
    EXIT_CONFIRMED,
    EXIT_WATCH,
    NO_SELL,
    ODD_LOT_SELL_ALL_CONFLICT,
    REVIEW_POSITION_CHANGE,
    SELL_ALL_CANDIDATE,
    UNKNOWN,
    SellError,
    SellPosition,
    SellState,
    combine,
    compute_sell,
    judge_position,
    top_trim_done,
)
from dplan.quant.trim import TrimPosition, compute_trim

CFG, TRIM_CFG = load_sell_config(), load_trim_config()

SEVERE = {"hold_score": -0.5, "ma_distance_atr": -2.0, "rm20": -2.0, "H_tilde": -0.5, "F": -0.5}
MILD = {"hold_score": 0.0, "ma_distance_atr": -0.2, "rm20": -0.2, "H_tilde": 0.0, "F": 0.0}
HEALTHY = {"hold_score": 0.2, "ma_distance_atr": 0.5, "rm20": 0.3, "H_tilde": 0.1, "F": 0.1}
CALM = {"hold_status": "HOLD", "healthy": True}


def row(shares: int, factors: dict = MILD, **kw) -> pd.Series:  # noqa: ANN003
    base = {
        "shares": shares, "official_close_price": 100.0, "weight_cap": 0.10, "over_weight": False,
        "ledger_note": "", "hold_status": "REVIEW_RISK", "ready": True, "healthy": False,
        "hard_risk": False, **factors,
    }  # fmt: skip
    return pd.Series(base | kw)


def judge(prev, r, trim=None, link="CONTINUOUS"):  # noqa: ANN001, ANN201
    return judge_position(prev, r, trim, link=link, cfg=CFG, trim_cfg=TRIM_CFG)


def test_severe_weakness_needs_two_days() -> None:
    pos, out = judge(None, row(100_000, SEVERE))
    assert (out["status"], out["severe_streak"], pos.pending_exit) == (EXIT_WATCH, 1, False)
    pos, out = judge(pos, row(100_000, SEVERE))
    assert out["status"] == SELL_ALL_CANDIDATE and out["trigger_reason"] == "SEVERE_WEAKNESS"
    assert (out["proposed_target_shares"], out["proposed_sell_shares"], out["target_weight"]) == (
        0, 100_000, 0.0,
    )  # fmt: skip


def test_one_severe_day_is_not_an_exit() -> None:
    pos, _ = judge(None, row(100_000, SEVERE))
    pos, out = judge(pos, row(100_000, MILD))
    assert out["status"] == NO_SELL and pos.severe_streak == 0


def test_hard_risk_is_at_once_and_a_single_lot_can_go() -> None:
    pos, out = judge(None, row(1_000, MILD, hard_risk=True))
    assert out["status"] == SELL_ALL_CANDIDATE and out["proposed_sell_shares"] == 1_000
    assert pos.trigger_reason == "HARD_RISK"


def test_two_healthy_days_cancel_the_intent() -> None:
    pos, _ = judge(None, row(100_000, MILD, hard_risk=True))
    pos, out = judge(pos, row(100_000, HEALTHY, **CALM))
    assert out["status"] == SELL_ALL_CANDIDATE and pos.recovery_streak == 1  # one day is not enough
    pos, out = judge(pos, row(100_000, HEALTHY, **CALM))
    assert out["status"] == EXIT_CANCELLED and not pos.pending_exit


def test_unknown_day_neither_cancels_nor_counts_as_healthy() -> None:
    pos, _ = judge(None, row(100_000, MILD, hard_risk=True))
    pos, _ = judge(pos, row(100_000, HEALTHY, **CALM))
    pos, _ = judge(pos, row(100_000, HEALTHY, hold_status="UNKNOWN", ready=False))
    pos, out = judge(pos, row(100_000, HEALTHY, **CALM))
    assert out["status"] == SELL_ALL_CANDIDATE and pos.recovery_streak == 1


def test_a_gap_resets_streaks_but_keeps_the_intent() -> None:
    pos, _ = judge(None, row(100_000, SEVERE))
    pos, out = judge(pos, row(100_000, SEVERE), link="GAP")
    assert out["status"] == UNKNOWN and pos.severe_streak == 0
    pending = SellPosition(pending_exit=True, last_actual_shares=100_000, trigger_reason="HARD")
    _, out = judge(pending, row(100_000, HEALTHY, **CALM), link="GAP")
    assert out["status"] == SELL_ALL_CANDIDATE and out["recovery_streak"] == 0


def test_spec_top_trim_example() -> None:
    """SELL spec §4.3: anchor 5,000 shares keeps 2,000 at level 3 (a 60% cut, not 75%)."""
    trim = TrimPosition(episode_active=True, anchor_shares=5_000, cumulative_level=3)
    assert top_trim_done(trim, 2_000, TRIM_CFG) == (True, 2_000)
    assert top_trim_done(trim, 5_000, TRIM_CFG)[0] is False  # proposed, never filled
    reconcile = trim.model_copy(update={"reconcile_required": True})
    assert top_trim_done(reconcile, 2_000, TRIM_CFG)[0] is False


def test_weak_after_the_top_trim_exits_after_two_days() -> None:
    trim = TrimPosition(episode_active=True, anchor_shares=100_000, cumulative_level=3)
    pos, out = judge(None, row(25_000, MILD), trim)
    assert out["status"] == EXIT_WATCH and out["post_trim_streak"] == 1
    pos, out = judge(pos, row(25_000, MILD), trim)
    assert out["status"] == SELL_ALL_CANDIDATE and pos.trigger_reason == "POST_TRIM_WEAKNESS"
    _, out = judge(None, row(100_000, MILD), trim)  # the trim never filled: no such exit
    assert out["status"] == NO_SELL and not out["post_trim_complete"]


def test_odd_lot_cannot_be_sold_all() -> None:
    pos, out = judge(None, row(15_050, MILD, hard_risk=True))
    assert out["status"] == ODD_LOT_SELL_ALL_CONFLICT and pos.pending_exit
    assert out["proposed_sell_shares"] == 0


def test_shares_rising_under_an_intent_pause_then_sell_everything() -> None:
    pending = SellPosition(pending_exit=True, last_actual_shares=50_000, trigger_reason="HARD_RISK")
    pos, out = judge(pending, row(60_000, MILD))
    assert out["status"] == REVIEW_POSITION_CHANGE and pos.pending_exit
    _, out = judge(pos, row(60_000, MILD))  # stable the next day: the whole 60,000 goes
    assert out["status"] == SELL_ALL_CANDIDATE and out["proposed_sell_shares"] == 60_000


def test_combine_prefers_sell_all_and_suppresses_blocked_trims() -> None:
    signals = pd.DataFrame(
        {
            "status": [SELL_ALL_CANDIDATE, ODD_LOT_SELL_ALL_CONFLICT, NO_SELL, NO_SELL],
            "pending_exit": [True, True, False, False],
            "shares": [10_000, 15_050, 20_000, 5_000],
            "trim_candidate": [True, True, True, False],
            "trim_target_shares": [7_000, 11_000, 15_000, None],
            "trim_target_weight": [0.007, 0.011, 0.015, None],
        },
        index=["A", "B", "C", "D"],
    )
    plan, blocked = combine(signals)
    assert list(plan.index) == ["A", "C"]
    assert plan.loc["A", "action"] == "SELL_ALL" and plan.loc["A", "sell_shares"] == 10_000
    assert plan.loc["C", "action"] == "TRIM" and plan.loc["C", "sell_shares"] == 5_000
    assert blocked == [f"B {ODD_LOT_SELL_ALL_CONFLICT}"]


# --- The module on synthetic data --------------------------------------------------------------


def run(data, pool, pack, sell_pack=None, previous=None):  # noqa: ANN001, ANN201
    h = hold(data, pool, pack)
    t = compute_trim(h, pack, TRIM_CFG, None,
                     as_of=AS_OF, trade_date=TRADE, team_id="T", dates=data.dates)  # fmt: skip
    return compute_sell(h, t, sell_pack or pack, CFG, TRIM_CFG, previous,
                        as_of=AS_OF, trade_date=TRADE, team_id="T", dates=data.dates)  # fmt: skip


def previous_state(data, positions: dict[str, SellPosition]) -> SellState:  # noqa: ANN001
    day_before = data.dates[data.dates < pd.Timestamp(AS_OF)][-1].date()
    return SellState(version=CFG.version, team_id="T", as_of_date=day_before, positions=positions)


def test_an_intent_gone_from_the_ledger_is_confirmed() -> None:
    data, pool = synthetic()
    pending = SellPosition(pending_exit=True, last_actual_shares=30_000, trigger_reason="HARD_RISK")
    result = run(data, pool, make_pack(data, {"S00": 300_000, "S01": 300_000}),
                 previous=previous_state(data, {"S05": pending}))  # fmt: skip
    assert result.signals.loc["S05", "status"] == EXIT_CONFIRMED
    assert result.quality["exits_confirmed"] == ["S05"]
    assert set(result.state.positions) == {"S00", "S01"}
    assert not result.signals["plan_ready"].any()  # 2 holdings: the batch is never compliant


def test_unknown_ledger_confirms_nothing() -> None:
    data, pool = synthetic()
    pending = SellPosition(pending_exit=True, last_actual_shares=30_000)
    pack = make_pack(data, {"S00": 300_000}, missing=["prev_settlement"])
    result = run(data, pool, pack, previous=previous_state(data, {"S05": pending}))
    assert not result.state.usable and result.state.positions == {"S05": pending}
    assert result.signals.empty and result.plan.empty


def test_hold_and_trim_from_different_packs_are_refused() -> None:
    data, pool = synthetic()
    with pytest.raises(SellError):
        run(data, pool, make_pack(data, {"S00": 300_000}), make_pack(data, {"S00": 200_000}))
