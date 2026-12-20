"""SWAP module: replacement and cash allocation within every limit, the compliance fill, the
day-1 build, cooldown, the opportunity pair (confirmation, selection, batch feasibility) and the
state checks."""

import pandas as pd
import pytest
from test_quant_buy import AS_OF, TRADE, synthetic
from test_quant_hold import make_pack

from dplan.orders import target_shares
from dplan.quant.buy import compute_buy
from dplan.quant.config import (
    load_buy_config,
    load_hold_config,
    load_sell_config,
    load_swap_config,
    load_trim_config,
)
from dplan.quant.hold import compute_hold
from dplan.quant.sell import compute_sell
from dplan.quant.state import StateError
from dplan.quant.swap import (
    ALLOCATION,
    COMPLIANCE_FILL,
    INITIAL_BUILD,
    INITIAL_BUILD_REQUIRED,
    OPPORTUNITY_IN,
    OPPORTUNITY_OUT,
    Buyable,
    SwapError,
    SwapPosition,
    SwapState,
    allocate,
    compute_swap,
    min_new_shares,
)
from dplan.quant.trim import compute_trim

CFG = load_swap_config()
NAV = 1_000_000_000


def stock(pref: float, group: int = 9, **kw) -> Buyable:  # noqa: ANN003
    base = {"price": 100.0, "group": group, "max_value": 0.08 * NAV, "max_buy_value": 1e12,
            "preference": pref, "min_shares": 100_000}  # fmt: skip
    return Buyable(**(base | kw))


def portfolio(n: int, shares: int = 450_000) -> tuple[dict, dict, dict]:
    current = {f"H{i:02d}": shares for i in range(n)}
    return current, dict.fromkeys(current, 100.0), {c: i % 9 for i, c in enumerate(current)}


def alloc(current, buyable, prices, groups, cash, **kw):  # noqa: ANN001, ANN003, ANN201
    kw = {"min_holdings": 20, "cash_target": 0.15} | kw
    return allocate(current, {}, buyable, prices, groups, cash=cash, nav=NAV, cfg=CFG, **kw)


def cash_ratio(target: dict, current: dict, cash: float) -> float:
    bought = sum((target[c] - current.get(c, 0)) * 100.0 for c in target)
    return (cash - bought * 1.001425) / (NAV - bought * 0.001425)


# --- Allocation --------------------------------------------------------------------------------


def test_minimum_new_position_is_one_percent_in_whole_lots() -> None:
    assert min_new_shares(NAV, 2585.0, 0.01) == 4_000  # 10,000,000 / 2,585,000 = 3.87 lots
    assert min_new_shares(NAV, 13100.0, 0.01) == 1_000  # less than one lot: still one


def test_replacement_to_twenty_then_cash_to_target() -> None:
    current, prices, groups = portfolio(18)  # 18 x 4.5% = 81%, cash 19%
    buyable = {"N0": stock(0.6), "N1": stock(0.3), "N2": stock(0.1)}
    out = alloc(current, buyable, prices, groups, 0.19 * NAV)
    held = [c for c, q in out.target.items() if q > 0]
    assert len(held) >= 20 and out.target["N0"] >= 100_000 and out.target["N1"] >= 100_000
    assert 0.14 < cash_ratio(out.target, current, 0.19 * NAV) <= 0.15
    assert out.target["N0"] >= out.target["N1"]  # more money to the higher preference
    assert not out.problems


def test_without_spreading_a_new_stock_opens_only_when_the_held_ones_are_full() -> None:
    current, prices, groups = portfolio(20, shares=300_000)  # 60%, cash 40%
    buyable = {c: stock(1.0, group=groups[c]) for c in current} | {"N0": stock(0.5)}
    out = alloc(current, buyable, prices, groups, 0.40 * NAV, spread_new=False, cash_target=0.22)
    assert out.target.get("N0", 0) == 0  # the 20 held stocks took the money
    assert cash_ratio(out.target, current, 0.40 * NAV) <= 0.22
    full = {c: stock(1.0, group=groups[c], max_value=0.03 * NAV) for c in current}  # all at cap
    out = alloc(current, full | {"N0": stock(0.5)}, prices, groups, 0.40 * NAV,
                spread_new=False, cash_target=0.22)  # fmt: skip
    assert out.target["N0"] > 0  # nothing held could take more: the next stock opens


def test_buys_stop_at_liquidity_and_group_limits() -> None:
    current, prices, groups = portfolio(20)
    groups |= {"H00": 5, "H01": 5, "H02": 5, "H03": 5, "H04": 5, "H05": 5}  # group 5 at 27%
    buyable = {"LQ": stock(0.5, max_buy_value=5e6), "GR": stock(0.5, group=5)}
    out = alloc(current, buyable, prices, groups, 0.10 * NAV)
    assert out.target.get("GR", 0) == 0  # 1% more would put group 5 over 30%
    assert out.target.get("LQ", 0) == 0  # 1% of NAV is more than 5% of its traded value


def test_cash_safety_buffer_blocks_a_replacement() -> None:
    current, prices, groups = portfolio(19, shares=487_000)  # cash about 2.5%
    out = alloc(current, {"N0": stock(1.0)}, prices, groups, 0.025 * NAV)
    assert out.target.get("N0", 0) == 0  # a 1% buy would leave cash under 2%


def test_forced_buy_that_does_not_fit_is_reported() -> None:
    current, prices, groups = portfolio(20)
    out = alloc(current, {"N0": stock(1.0, max_buy_value=1e6)}, prices, groups, 0.10 * NAV,
                forced={"N0": 100_000})  # fmt: skip
    assert out.problems == ["FORCED_BUY_INFEASIBLE: N0"]


# --- The module on synthetic data --------------------------------------------------------------


def day(data, pool, shares: dict, candidates=None, mode="SIGNAL_BUY", cash=5e7):  # noqa: ANN001, ANN201
    """One day of BUY -> HOLD -> TRIM -> SELL. The market is made liquid (synthetic volumes are
    too small for 1% positions), HOLD is pinned to healthy (no sells, no trims), and
    `candidates`, when given, replaces BUY's candidate list."""
    raw = data.panel("close_raw", until=AS_OF).iloc[-1]
    nav = cash + sum(s * raw[c] for c, s in shares.items())
    account = {"cash": cash, "cash_ratio_tradable": cash / nav, "nav_tradable": nav, "aum": nav,
               "receivable_cash": 0, "holdings_count": len(shares)}  # fmt: skip
    rows = [{"code": c, "shares": s, "receivable_shares": 0, "close_price": float(raw[c]),
             "tradable_weight": s * float(raw[c]) / nav} for c, s in shares.items()]  # fmt: skip
    pack = make_pack(data, shares, account=account, holdings=rows)
    buy = compute_buy(data, pool, load_buy_config(), as_of=AS_OF, trade_date=TRADE, mode=mode)
    s = buy.signals
    s["amount_twd_asof"] = 1e10
    if candidates is not None:
        s["candidate"] = s.index.isin(candidates)
        s["buy_preference"] = 0.0
        s.loc[candidates, "buy_preference"] = 1 / len(candidates) if candidates else 0.0
    hold = compute_hold(data, pool, s, load_hold_config(), pack, None,
                        as_of=AS_OF, trade_date=TRADE, team_id="T")  # fmt: skip
    if not hold.signals.empty:
        hold.signals[["status", "hard_risk", "healthy"]] = ["HOLD", False, True]
    kw = {"as_of": AS_OF, "trade_date": TRADE, "team_id": "T", "dates": data.dates}
    trim = compute_trim(hold, pack, load_trim_config(), None, **kw)
    sell = compute_sell(hold, trim, pack, load_sell_config(), load_trim_config(), None, **kw)
    return buy, hold, sell, pack


def swap(data, pool, inputs, previous=None):  # noqa: ANN001, ANN201
    return compute_swap(*inputs, pool, CFG, previous,
                        as_of=AS_OF, trade_date=TRADE, team_id="T", dates=data.dates)  # fmt: skip


def previous_state(data, pool, fingerprint: str, **positions: SwapPosition) -> SwapState:  # noqa: ANN001
    day_before = data.dates[data.dates < pd.Timestamp(AS_OF)][-1].date()
    known = {c: SwapPosition() for c in pool.codes} | positions
    return SwapState(version=CFG.version, team_id="T", as_of_date=day_before,
                     config_fingerprint=fingerprint, positions=known)  # fmt: skip


def book(data, codes: list[str], value: float) -> dict[str, int]:  # noqa: ANN001
    raw = data.panel("close_raw", until=AS_OF).iloc[-1]
    return {c: int(value / raw[c] // 1000 * 1000) for c in codes}


def twenty(data) -> dict[str, int]:  # noqa: ANN001
    """20 holdings of about 4.5% each; S01 is small (0.45%)."""
    codes = [c for c in data.codes if c not in ("S00", "S02", "S05", "S06")]
    return book(data, codes, 45e6) | {"S01": 100_000}


def test_signal_buy_on_the_first_day_is_left_to_the_initial_build() -> None:
    data, pool = synthetic()
    result = swap(data, pool, day(data, pool, {}, ["S00"]))
    assert result.quality["initial_build"] == INITIAL_BUILD_REQUIRED and result.plan.empty


def test_initial_build_buys_20_stocks_and_leaves_about_20_percent_cash() -> None:
    data, pool = synthetic()
    result = swap(data, pool, day(data, pool, {}, mode="INITIAL_BUILD", cash=1e9))
    plan, basket = result.plan, result.quality["basket"]
    assert len(plan) == 20 and (plan["origin"] == INITIAL_BUILD).all()
    assert (plan["action"] == "BUY").all() and result.quality["plan_ready"]
    assert 0.19 < basket["cash_ratio_after"] <= 0.20
    for code, r in plan.iterrows():
        assert target_shares(r["target_weight"], 1e9, r["price"]) == r["target_shares"], code


def test_initial_build_mode_on_a_normal_day_is_refused() -> None:
    data, pool = synthetic()
    with pytest.raises(SwapError):
        swap(data, pool, day(data, pool, twenty(data), mode="INITIAL_BUILD"))


def test_compliance_fill_restores_twenty_holdings() -> None:
    data, pool = synthetic()
    inputs = day(data, pool, book(data, data.codes[:18], 45e6), [], cash=1.9e8)
    result = swap(data, pool, inputs)
    plan = result.plan
    assert set(plan.index) == {"S19", "S23"}  # the two best S among the stocks not held
    assert (plan["origin"] == COMPLIANCE_FILL).all() and (plan["action"] == "BUY").all()
    assert result.quality["basket"]["holdings_after"] == 20 and result.quality["plan_ready"]


def test_compliance_fill_brings_cash_under_24_percent() -> None:
    data, pool = synthetic()
    inputs = day(data, pool, book(data, data.codes[:20], 35e6), [], cash=3e8)
    result = swap(data, pool, inputs)
    assert 0.22 < result.quality["basket"]["cash_ratio_after"] <= 0.24
    assert (result.plan["origin"] == COMPLIANCE_FILL).all()
    assert (result.plan["action"] == "ADD").all()  # the held stocks take it; nothing new opens
    assert result.quality["plan_ready"]


def test_buys_skip_the_cooldown_and_encode_their_weights() -> None:
    data, pool = synthetic()
    inputs = day(data, pool, {"S01": 100_000, "S04": 300_000}, ["S00", "S03", "S10"])
    fingerprint = swap(data, pool, inputs).quality["config_fingerprint"]
    sold_yesterday = SwapPosition(last_actual_shares=100_000, held_observations=7)
    result = swap(data, pool, inputs, previous_state(data, pool, fingerprint, S03=sold_yesterday))

    assert result.state.positions["S03"].exit_age == 0
    assert result.quality["excluded_buys"]["S03"].startswith("re-entry cooldown")
    plan = result.plan
    assert "S03" not in plan.index  # the cooldown holds for the compliance fill too
    assert set(plan.index[plan["origin"] == ALLOCATION]) == {"S00", "S10"}
    nav = inputs[3].account.nav_tradable
    for code, r in plan.iterrows():
        assert target_shares(r["target_weight"], round(nav), r["price"]) == r["target_shares"], code
    buys = set(plan.index[plan["action"].isin(["BUY", "ADD"])])
    assert set(plan.index[plan["origin"] == COMPLIANCE_FILL]) == buys - {"S00", "S10"}
    assert plan.loc["S04", "origin"] == "RISK_TRIM"  # 33% of this small NAV: cut, never bought
    assert result.quality["basket"]["holdings_after"] == 20 and result.quality["plan_ready"]


def test_opportunity_pair_needs_two_days_then_swaps_in_one_batch() -> None:
    data, pool = synthetic()
    inputs = day(data, pool, twenty(data), ["S00"])
    fingerprint = swap(data, pool, inputs).quality["config_fingerprint"]
    observed = SwapPosition(last_actual_shares=100_000, held_observations=6)

    first = swap(data, pool, inputs, previous_state(data, pool, fingerprint, S01=observed))
    pair = first.pairs.set_index("pair").loc["S01>S00"]
    assert (pair["streak"], pair["confirmed"], pair["selected"]) == (1, False, False)
    assert first.plan.empty and first.quality["plan_ready"]

    previous = previous_state(data, pool, fingerprint, S01=observed)
    previous.pairs = {"S01>S00": 1}
    second = swap(data, pool, inputs, previous)
    assert second.quality["opportunity_pair"] == "S01>S00"
    assert second.plan.loc["S01", "origin"] == OPPORTUNITY_OUT
    assert second.plan.loc["S01", "target_weight"] == 0.0
    assert second.plan.loc["S00", "origin"] == OPPORTUNITY_IN
    assert second.quality["intent"] == "hold" and second.quality["plan_ready"]
    assert second.state.pairs["S01>S00"] == 2


def test_state_from_other_settings_is_refused() -> None:
    data, pool = synthetic()
    inputs = day(data, pool, {"S01": 100_000}, ["S00"])
    with pytest.raises(StateError):
        swap(data, pool, inputs, previous_state(data, pool, "another fingerprint"))


def test_everything_sold_is_a_replacement_day_not_a_first_day() -> None:
    data, pool = synthetic()
    inputs = day(data, pool, {}, ["S00", "S10"])
    fingerprint = swap(data, pool, day(data, pool, {"S01": 100_000}, ["S00"])).quality[
        "config_fingerprint"
    ]
    held = SwapPosition(last_actual_shares=100_000, held_observations=3)
    result = swap(data, pool, inputs, previous_state(data, pool, fingerprint, S01=held))
    assert "initial_build" not in result.quality
    assert set(result.plan.index[result.plan["origin"] == ALLOCATION]) == {"S00", "S10"}
    assert result.state.positions["S01"].exit_age == 0


def test_group_over_its_cap_through_drift_is_an_advisory_not_a_block() -> None:
    data, pool = synthetic()
    group_1 = book(data, pool.members(1), 60e6)  # 6 x 6% = 36% > 30%, only through drift
    others = book(data, [c for c in data.codes if pool.group_of[c] != 1][:14], 35e6)
    result = swap(data, pool, day(data, pool, group_1 | others, [], cash=1.5e8))
    assert result.plan.empty and result.quality["plan_ready"]
    assert result.quality["advisories"][0].startswith("REVIEW_RISK: over the group cap [1]")
