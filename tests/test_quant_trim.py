"""TRIM module: severity, cumulative levels on a fixed anchor (spec §4 table), cap correction,
lot rules, weight encoding and the batch precheck."""

from decimal import Decimal

import pandas as pd
import pytest
from test_quant_buy import AS_OF, TRADE, synthetic
from test_quant_hold import hold, make_pack

from dplan.orders import target_shares
from dplan.quant.basket import day_fee, encode_weight, precheck
from dplan.quant.config import load_trim_config
from dplan.quant.trim import (
    NO_LOT_REDUCTION,
    ODD_LOT_REVIEW,
    REVIEW_POSITION_CHANGE,
    REVIEW_SELL,
    TARGET_REACHED,
    TRIM_CANDIDATE,
    TrimError,
    TrimPosition,
    compute_trim,
    plan_position,
    severity,
)

CFG = load_trim_config()
NAV = 1_000_000_000

MILD = {
    "hold_score": 0.0,
    "ma_distance_atr": -0.2,
    "rm20": -0.2,
    "H_tilde": 0.0,
    "F": 0.0,
}  # level 1
MEDIUM = {
    "hold_score": -0.3,
    "ma_distance_atr": -1.0,
    "rm20": -1.0,
    "H_tilde": -0.2,
    "F": -0.1,
}  # 2


def row(shares: int, factors: dict = MILD, **kw) -> pd.Series:  # noqa: ANN003
    base = {
        "shares": shares, "official_close_price": 100.0, "weight_cap": 0.10, "over_weight": False,
        "ledger_note": "", "hold_status": "REVIEW_RISK", "ready": True, "healthy": False,
        "hard_risk": False, **factors,
    }  # fmt: skip
    return pd.Series(base | kw)


def plan(prev: TrimPosition | None, r: pd.Series) -> tuple[TrimPosition, dict]:
    return plan_position(prev, r, link="CONTINUOUS", nav=NAV, cfg=CFG)


def test_severity_and_levels() -> None:
    assert severity(row(1, MILD), CFG) == pytest.approx(0.0768, abs=1e-3)  # level 1
    assert severity(row(1, MEDIUM), CFG) == pytest.approx(0.4777, abs=1e-3)  # level 2


def test_spec_anchor_table() -> None:
    """TRIM spec §4: anchor 100,000 shares; the anchor stays, the level only rises."""
    pos, out = plan(None, row(100_000, MILD))
    assert (out["status"], out["proposed_target_shares"], out["proposed_sell_shares"]) == (
        TRIM_CANDIDATE, 75_000, 25_000,
    )  # fmt: skip
    pos, out = plan(pos, row(75_000, MILD))  # executed: same level, nothing more
    assert out["status"] == TARGET_REACHED and out["proposed_sell_shares"] == 0
    pos, out = plan(pos, row(75_000, MEDIUM))  # level 2 on the same anchor
    assert (out["proposed_target_shares"], out["proposed_sell_shares"]) == (50_000, 25_000)
    assert pos.anchor_shares == 100_000 and pos.cumulative_level == 2


def test_unfilled_trim_is_proposed_again_from_actual_shares() -> None:
    pos, _ = plan(None, row(100_000, MILD))
    _, out = plan(pos, row(100_000, MEDIUM))  # yesterday's 25,000 never filled; now level 2
    assert out["proposed_sell_shares"] == 50_000


def test_never_buys_back_below_target() -> None:
    pos, _ = plan(None, row(100_000, MEDIUM))
    _, out = plan(pos, row(40_000, MEDIUM))  # already below the 50,000 target
    assert out["status"] == TARGET_REACHED and out["proposed_sell_shares"] == 0


def test_two_healthy_days_close_the_episode() -> None:
    pos, _ = plan(None, row(100_000, MILD))
    calm = {"hold_status": "HOLD", "healthy": True}
    pos, _ = plan(pos, row(75_000, MILD, **calm))
    assert pos.episode_active
    pos, _ = plan(pos, row(75_000, MILD, **calm))
    assert not pos.episode_active and pos.anchor_shares is None


def test_hard_risk_goes_to_sell() -> None:
    _, out = plan(None, row(100_000, MEDIUM, hard_risk=True))
    assert out["status"] == REVIEW_SELL and out["proposed_sell_shares"] == 0


def test_overweight_is_cut_to_cap_minus_buffer() -> None:
    _, out = plan(None, row(1_200_000, MILD, hold_status="REVIEW_COMPLIANCE", over_weight=True))
    assert out["cap_target_shares"] == 950_000  # 9.5% of 1e9 at 100
    assert out["proposed_target_shares"] == 950_000 and out["status"] == TRIM_CANDIDATE
    assert target_shares(out["target_weight"], NAV, 100.0) == 950_000


def test_lot_rules() -> None:
    _, out = plan(None, row(15_050, MEDIUM))
    assert out["status"] == ODD_LOT_REVIEW
    _, out = plan(None, row(1_000, MILD))  # 25% of one lot rounds to nothing
    assert out["status"] == NO_LOT_REDUCTION


def test_shares_rising_during_an_episode_need_review() -> None:
    pos, _ = plan(None, row(100_000, MILD))
    pos, out = plan(pos.model_copy(update={"last_actual_shares": 75_000}), row(90_000, MILD))
    assert out["status"] == REVIEW_POSITION_CHANGE and pos.reconcile_required


# --- Shared arithmetic -------------------------------------------------------------------------


def test_encoded_weight_gives_back_the_shares() -> None:
    for shares, price in [(950_000, 100.0), (73_000, 2585.0), (1_000, 13100.0)]:
        w = encode_weight(shares, price, NAV, 0.25)
        assert w is not None and target_shares(w, NAV, price) == shares
    assert encode_weight(300_000, 1000.0, NAV, 0.10) is None  # 30% cannot be under a 10% cap


def test_fee_is_rounded_half_up_on_the_day_total() -> None:
    assert day_fee(Decimal("1000000")) == Decimal("1425")
    assert day_fee(Decimal("351")) == Decimal("1")  # 0.500175 rounds up


def test_precheck_flags_cash_and_count() -> None:
    current = {f"S{i}": 10_000 for i in range(20)}
    prices = dict.fromkeys(current, 100.0)
    caps = dict.fromkeys(current, 0.10)
    check = precheck(current, {"S0": 0}, prices, cash=245_000_000, nav=265_000_000,
                     caps=caps, min_holdings=20, max_holdings=30, cash_max=0.25)  # fmt: skip
    assert any(p.startswith("NEEDS_REALLOCATION") for p in check.problems)
    assert any(p.startswith("NEEDS_REPLACEMENT") for p in check.problems)


# --- The module on synthetic data --------------------------------------------------------------


def test_trim_reads_hold_and_checks_the_batch() -> None:
    data, pool = synthetic()
    h = hold(data, pool, make_pack(data, {"S00": 300_000, "S01": 300_000}))
    result = compute_trim(h, make_pack(data, {"S00": 300_000, "S01": 300_000}), CFG, None,
                          as_of=AS_OF, trade_date=TRADE, team_id="T", dates=data.dates)  # fmt: skip
    assert list(result.signals.index) == ["S00", "S01"]
    assert set(result.state.positions) == {"S00", "S01"}
    assert not result.signals["plan_ready"].any()  # 2 holdings: the batch is never compliant
    assert "NEEDS_REPLACEMENT" in result.signals["basket_status"].iloc[0]


def test_hold_from_another_datapack_is_refused() -> None:
    data, pool = synthetic()
    h = hold(data, pool, make_pack(data, {"S00": 300_000}))
    with pytest.raises(TrimError):
        compute_trim(h, make_pack(data, {"S00": 200_000}), CFG, None,
                     as_of=AS_OF, trade_date=TRADE, team_id="T", dates=data.dates)  # fmt: skip
