"""SWAP with the review stage's overrides: exclude, preference, delay, add, reduce, reject_swap,
and the overrides the rules refuse (delaying a locked sell, touching an unhealthy holding)."""

import pytest
from test_quant_buy import AS_OF, TRADE, synthetic
from test_quant_swap import CFG, book, day, previous_state, twenty

from dplan.quant.swap import (
    REVIEW_ADD,
    REVIEW_TRIM,
    Overrides,
    SwapError,
    SwapPosition,
    compute_swap,
)

HELD = [f"S{i:02d}" for i in range(6, 24)]  # 18 holdings; S00 and S01 are the candidates


def run(data, pool, inputs, overrides=None, previous=None):  # noqa: ANN001, ANN201
    return compute_swap(*inputs, pool, CFG, previous, as_of=AS_OF, trade_date=TRADE,
                        team_id="T", dates=data.dates, overrides=overrides)  # fmt: skip


def eighteen(data, pool):  # noqa: ANN001, ANN201
    """18 holdings of 4.5% of 1e9, cash 2.4e8 (23%): the signals buy S00 and S01 to reach 20."""
    return day(data, pool, book(data, HELD, 45e6), ["S00", "S01"], cash=2.4e8)


def with_trim(inputs, code: str, over_weight: bool = False):  # noqa: ANN001, ANN201
    """SELL's plan with one ordinary TRIM of `code` (a quarter of its lots)."""
    buy, hold, sell, pack = inputs
    shares = int(hold.signals.loc[code, "shares"])
    target = shares - shares // 4000 * 1000
    sell.plan.loc[code] = {"action": "TRIM", "shares": shares, "target_shares": target,
                           "target_weight": 0.03, "sell_shares": shares - target,
                           "plan_ready": False}  # fmt: skip
    hold.signals.loc[code, "over_weight"] = over_weight
    return buy, hold, sell, pack


def test_excluded_candidate_is_not_bought_and_the_count_still_holds() -> None:
    data, pool = synthetic()
    inputs = eighteen(data, pool)
    assert {"S00", "S01"} <= set(run(data, pool, inputs).plan.index)
    result = run(data, pool, inputs, Overrides(exclude=["S00"]))
    assert "S00" not in result.plan.index and "S01" in result.plan.index
    assert result.quality["basket"]["holdings_after"] >= 20 and result.quality["plan_ready"]


def test_preference_multiplier_moves_money_between_candidates() -> None:
    data, pool = synthetic()
    inputs = eighteen(data, pool)
    base = run(data, pool, inputs).plan
    more = run(data, pool, inputs, Overrides(preference={"S01": 1.5, "S00": 0.5})).plan
    value = lambda p, c: p.loc[c, "target_shares"] * p.loc[c, "price"]  # noqa: E731
    assert value(more, "S01") > value(base, "S01") and value(more, "S00") < value(base, "S00")


def test_delay_keeps_the_shares_and_locked_sells_cannot_be_delayed() -> None:
    data, pool = synthetic()
    inputs = with_trim(eighteen(data, pool), "S06")
    assert run(data, pool, inputs).plan.loc["S06", "origin"] == "RISK_TRIM"
    delayed = run(data, pool, inputs, Overrides(delay=["S06"]))
    assert "S06" not in delayed.plan.index  # nothing sold, and not bought either
    locked = with_trim(eighteen(data, pool), "S06", over_weight=True)  # a cut back under the cap
    with pytest.raises(SwapError):
        run(data, pool, locked, Overrides(delay=["S06"]))


def test_add_and_reduce_move_a_healthy_holding_by_whole_lots() -> None:
    data, pool = synthetic()
    inputs = eighteen(data, pool)
    nav = inputs[3].account.nav_tradable
    result = run(data, pool, inputs, Overrides(add={"S06": 0.01}, reduce={"S07": 0.01}))
    plan = result.plan
    up, down = plan.loc["S06"], plan.loc["S07"]
    assert up["origin"] == REVIEW_ADD and up["action"] == "ADD"
    assert down["origin"] == REVIEW_TRIM and down["action"] == "TRIM"
    assert 0 < (up["target_shares"] - up["shares"]) * up["price"] <= 0.01 * nav
    assert 0 < (down["shares"] - down["target_shares"]) * down["price"] <= 0.01 * nav


def test_add_or_reduce_on_anything_but_a_healthy_holding_is_refused() -> None:
    data, pool = synthetic()
    inputs = eighteen(data, pool)
    with pytest.raises(SwapError):
        run(data, pool, inputs, Overrides(add={"S00": 0.01}))  # not held
    with pytest.raises(SwapError):
        run(data, pool, inputs, Overrides(add={"S06": 0.01}, reduce={"S06": 0.01}))
    inputs[1].signals.loc["S08", "status"] = "HOLD_GRACE"
    with pytest.raises(SwapError):
        run(data, pool, inputs, Overrides(reduce={"S08": 0.01}))


def test_reject_swap_keeps_a_confirmed_pair_out() -> None:
    data, pool = synthetic()
    inputs = day(data, pool, twenty(data), ["S00"])
    fingerprint = run(data, pool, inputs).quality["config_fingerprint"]
    observed = SwapPosition(last_actual_shares=100_000, held_observations=6)
    previous = previous_state(data, pool, fingerprint, S01=observed)
    previous.pairs = {"S01>S00": 1}
    assert run(data, pool, inputs, previous=previous).quality["opportunity_pair"] == "S01>S00"
    rejected = run(data, pool, inputs, Overrides(reject_swap=True), previous=previous)
    assert rejected.quality["opportunity_pair"] is None and rejected.plan.empty
    pair = rejected.pairs.set_index("pair").loc["S01>S00"]
    assert pair["reason"] == "rejected by the review"
