"""HOLD module: the observation state machine (spec §8 table), state continuity, ledger checks."""

from datetime import date

import pandas as pd
import pytest
from test_quant_buy import AS_OF, TRADE, synthetic

from dplan.datapack import DataPack
from dplan.quant.buy import compute_buy
from dplan.quant.config import load_buy_config, load_hold_config
from dplan.quant.hold import (
    HOLD,
    HOLD_GRACE,
    REVIEW_COMPLIANCE,
    REVIEW_RISK,
    REVIEW_UNIVERSE,
    UNKNOWN,
    DaySignal,
    HoldPosition,
    HoldState,
    compute_hold,
    step,
)
from dplan.quant.state import StateError, continuity

CFG = load_hold_config()
WEAK = DaySignal(known=True, healthy=False, weak=True, hard_risk=False)
HEALTHY = DaySignal(known=True, healthy=True, weak=False, hard_risk=False)
NEUTRAL = DaySignal(known=True, healthy=False, weak=False, hard_risk=False)
HARD = DaySignal(known=True, healthy=False, weak=True, hard_risk=True)
UNKNOWN_DAY = DaySignal(known=False, healthy=False, weak=False, hard_risk=False)


def run_days(days: list[DaySignal], start: HoldPosition | None | str = "healthy"):  # noqa: ANN201
    """start: a previous position, None for a first evaluation, or 'healthy' (the default)."""
    pos, seen = (HoldPosition() if start == "healthy" else start), []
    for day in days:
        pos, status = step(pos, day, elapsed=1, cfg=CFG)
        seen.append((status, pos.episode_age, pos.recovery_streak))
    return seen


# --- State machine -----------------------------------------------------------------------------


def test_spec_example_table() -> None:
    """HOLD spec §8.2: weak, healthy, weak, neutral, healthy, healthy."""
    seen = run_days([WEAK, HEALTHY, WEAK, NEUTRAL, HEALTHY, HEALTHY])
    assert seen == [
        (HOLD_GRACE, 1, 0),
        (HOLD_GRACE, 2, 1),
        (HOLD_GRACE, 3, 0),
        (REVIEW_RISK, 4, 0),
        (REVIEW_RISK, 5, 1),
        (HOLD, 0, 0),  # two healthy days in a row close the episode
    ]


def test_neutral_after_healthy_stays_hold() -> None:
    assert run_days([HEALTHY, NEUTRAL, NEUTRAL]) == [(HOLD, 0, 0)] * 3


def test_first_evaluation_that_is_not_healthy_opens_an_episode() -> None:
    assert run_days([NEUTRAL], start=None) == [(HOLD_GRACE, 1, 0)]
    assert run_days([HEALTHY], start=None) == [(HOLD, 0, 0)]


def test_hard_risk_is_at_once_and_needs_two_healthy_days() -> None:
    seen = run_days([HARD, HEALTHY, HEALTHY])
    assert [s for s, _, _ in seen] == [REVIEW_RISK, REVIEW_RISK, HOLD]


def test_unknown_days_still_age_an_episode() -> None:
    seen = run_days([WEAK, UNKNOWN_DAY, UNKNOWN_DAY, UNKNOWN_DAY])
    assert seen[-1] == (UNKNOWN, 4, 0)  # missing data does not extend the observation
    _, status = step(HoldPosition(), UNKNOWN_DAY, elapsed=1, cfg=CFG)
    assert status == UNKNOWN


def test_a_gap_counts_every_missing_day() -> None:
    pos, _ = step(HoldPosition(), WEAK, elapsed=1, cfg=CFG)
    pos, status = step(pos, NEUTRAL, elapsed=3, cfg=CFG)
    assert pos.episode_age == 4 and status == REVIEW_RISK


# --- State continuity --------------------------------------------------------------------------


def state(as_of: date, **kw) -> HoldState:  # noqa: ANN003
    return HoldState(version=CFG.version, team_id="T", as_of_date=as_of, **kw)


DATES = pd.bdate_range("2026-09-28", "2026-10-02")


def test_continuity_detects_gaps_and_refuses_bad_states() -> None:
    kw = {"team_id": "T", "version": CFG.version, "dates": DATES}
    assert continuity(None, as_of=date(2026, 10, 1), **kw) == ("FIRST", 0)
    assert continuity(state(date(2026, 9, 30)), as_of=date(2026, 10, 1), **kw) == ("CONTINUOUS", 1)
    assert continuity(state(date(2026, 9, 28)), as_of=date(2026, 10, 1), **kw) == ("GAP", 3)
    with pytest.raises(StateError, match="never feed a run its own"):
        continuity(state(date(2026, 10, 1)), as_of=date(2026, 10, 1), **kw)
    with pytest.raises(StateError, match="is for"):
        continuity(state(date(2026, 9, 30)), as_of=date(2026, 10, 1), **{**kw, "team_id": "X"})
    with pytest.raises(StateError, match="unusable"):
        continuity(state(date(2026, 9, 30), usable=False), as_of=date(2026, 10, 1), **kw)


# --- The module on synthetic data --------------------------------------------------------------


def make_pack(data, shares: dict[str, int], **overrides) -> DataPack:  # noqa: ANN001, ANN003
    raw = data.panel("close_raw", until=AS_OF).iloc[-1]
    nav = 1_000_000_000.0
    rows = [
        {"code": c, "shares": s, "receivable_shares": 0, "close_price": float(raw[c]),
         "tradable_weight": s * float(raw[c]) / nav}
        for c, s in shares.items()
    ]  # fmt: skip
    pack = {
        "schema_version": "3.0", "doc_type": "DataPack", "team_id": "T",
        "trade_date": TRADE.isoformat(), "as_of_date": AS_OF.isoformat(),
        "generated_at": f"{AS_OF}T19:00:00+08:00", "missing": [],
        "prev_day_orders": {"outcome": "executed", "void_reasons": [], "excluded_codes": []},
        "account": {"cash": 5e7, "cash_ratio_tradable": 0.05, "nav_tradable": nav, "aum": nav,
                    "receivable_cash": 0, "holdings_count": len(rows)},
        "holdings": rows,
        "compliance": {"violations": 0, "notices": 0, "incidents": []},
    } | overrides  # fmt: skip
    return DataPack.model_validate(pack)


def hold(data, pool, pack, previous=None):  # noqa: ANN001, ANN201
    buy = compute_buy(data, pool, load_buy_config(), as_of=AS_OF, trade_date=TRADE)
    return compute_hold(
        data, pool, buy.signals, CFG, pack, previous, as_of=AS_OF, trade_date=TRADE, team_id="T"
    )


def test_every_tradable_holding_gets_a_status() -> None:
    data, pool = synthetic()
    result = hold(data, pool, make_pack(data, {"S00": 300_000, "S01": 300_000, "S02": 300_000}))
    s = result.signals
    assert list(s.index) == ["S00", "S01", "S02"]
    assert s["status"].isin([HOLD, HOLD_GRACE, REVIEW_RISK]).all()
    assert set(result.state.positions) == {"S00", "S01", "S02"}
    assert result.state.as_of_date == AS_OF


def test_over_weight_goes_to_compliance() -> None:
    data, pool = synthetic()
    raw = data.panel("close_raw", until=AS_OF).iloc[-1]["S00"]
    big = int(0.12e9 / raw // 1000 * 1000)  # 12% of NAV, cap 10%
    s = hold(data, pool, make_pack(data, {"S00": big})).signals
    assert s.loc["S00", "over_weight"]
    assert s.loc["S00", "status"] in {REVIEW_COMPLIANCE, REVIEW_RISK}
    assert "cap" in s.loc["S00", "reason"]


def test_holding_outside_the_pool_is_flagged() -> None:
    data, pool = synthetic()
    pack = make_pack(data, {"S00": 300_000})
    extra = pack.holdings[0].model_copy(update={"code": "9999"})
    pack = pack.model_copy(update={"holdings": [*pack.holdings, extra]})
    s = hold(data, pool, pack).signals
    assert s.loc["9999", "status"] == REVIEW_UNIVERSE


def test_official_price_mismatch_is_unknown_not_healthy() -> None:
    data, pool = synthetic()
    pack = make_pack(data, {"S02": 300_000})
    wrong = pack.holdings[0].model_copy(update={"close_price": pack.holdings[0].close_price + 1})
    s = hold(data, pool, pack.model_copy(update={"holdings": [wrong]})).signals
    assert not s.loc["S02", "ready"] and not s.loc["S02", "hold_approved"]


def test_unsettled_pack_writes_an_unusable_state() -> None:
    data, pool = synthetic()
    pack = make_pack(
        data, {}, missing=["prev_settlement"], as_of_date=None, account=None, holdings=None
    )
    result = hold(data, pool, pack)
    assert result.quality["ledger"] == "UNKNOWN" and not result.state.usable


def test_day_one_has_nothing_to_hold() -> None:
    data, pool = synthetic()
    result = hold(data, pool, make_pack(data, {}, as_of_date=None))
    assert result.signals.empty and result.quality["ledger"] == "EMPTY"
