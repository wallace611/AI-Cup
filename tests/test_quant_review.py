"""The review stage's rules: the choices each stock allows, what they change, how long they last."""

from datetime import date

import pandas as pd
from test_quant_reasoning import CODES, HELD, facts, plan, row

from dplan.quant.config import load_review_config
from dplan.quant.review import (
    ReviewState,
    carried_review,
    changes,
    next_review_state,
    options,
    overrides_for,
)

CFG = load_review_config()
SOLD, TRIMMED, NEW, FILL, OUT, IN = CODES[0], CODES[1], CODES[30], CODES[31], CODES[2], CODES[32]
GRACE = CODES[3]


def today(**kw):  # noqa: ANN003, ANN201
    rows = [
        row(SOLD, "SELL_ALL", "RISK_EXIT", 450_000, 0),
        row(TRIMMED, "TRIM", "RISK_TRIM", 450_000, 340_000),
        row(NEW, "BUY", "REPLACEMENT_OR_CASH_ALLOCATION", 0, 100_000),
        row(FILL, "BUY", "COMPLIANCE_FILL", 0, 100_000),
        row(OUT, "SELL_ALL", "OPPORTUNITY_OUT", 450_000, 0),
        row(IN, "BUY", "OPPORTUNITY_IN", 0, 150_000),
    ]
    p = plan(HELD, rows, **kw)
    p.stocks[GRACE] = facts(GRACE).model_copy(update={"statuses": {"hold": "HOLD_GRACE"}})
    return p


def test_each_kind_of_stock_gets_its_own_choices() -> None:
    p = today(locked_sells=[SOLD])
    assert options(SOLD, p, CFG) == ("follow",)  # hard-risk exit: locked
    assert options(TRIMMED, p, CFG) == ("follow", "delay")
    assert options(NEW, p, CFG) == ("follow", "less", "more", "skip")
    assert options(FILL, p, CFG) == ("follow", "skip")
    assert options(OUT, p, CFG) == ("follow", "reject") == options(IN, p, CFG)
    assert options(CODES[5], p, CFG) == ("keep", "add", "reduce")  # a healthy holding
    assert options(GRACE, p, CFG) == ("keep",)  # under observation: no add or reduce


def test_delays_stop_after_two_days_and_blocked_stocks_cannot_be_added() -> None:
    p = today(delays={TRIMMED: 2}, blocked={CODES[5]: 2})
    assert options(TRIMMED, p, CFG) == ("follow",)
    assert options(CODES[5], p, CFG) == ("keep", "reduce")


def test_choices_become_overrides_with_the_running_blocks() -> None:
    p = today(blocked={CODES[9]: 1})
    choices = {NEW: "more", FILL: "skip", TRIMMED: "delay", CODES[5]: "add", CODES[6]: "reduce",
               IN: "reject", CODES[7]: "keep"}  # fmt: skip
    o = overrides_for(choices, p, CFG)
    assert o.exclude == sorted([FILL, CODES[9]]) and o.delay == [TRIMMED]
    assert o.preference == {NEW: 1.5} and o.add == {CODES[5]: 0.01}
    assert o.reduce == {CODES[6]: 0.01} and o.reject_swap
    assert changes(choices) == sorted([NEW, FILL, TRIMMED, CODES[5], CODES[6], IN])


def test_blocks_last_three_days_and_delays_count_up() -> None:
    p = today(blocked={CODES[9]: 2}, delays={TRIMMED: 1})
    state = next_review_state(p, {FILL: "skip", TRIMMED: "delay"}, team_id="T", cfg=CFG)
    assert state.blocks == {CODES[9]: 2, FILL: 3} and state.delays == {TRIMMED: 2}

    dates = pd.DatetimeIndex(pd.bdate_range("2026-10-26", "2026-10-30"))
    previous = ReviewState(version=CFG.version, team_id="T", as_of_date=date(2026, 10, 27),
                           blocks={FILL: 3, CODES[9]: 1}, delays={TRIMMED: 2})  # fmt: skip
    nxt = carried_review(previous, as_of=date(2026, 10, 28), team_id="T", dates=dates, cfg=CFG)
    assert nxt.blocks == {FILL: 2} and nxt.delays == {TRIMMED: 2}  # one day later
    gap = carried_review(previous, as_of=date(2026, 10, 30), team_id="T", dates=dates, cfg=CFG)
    assert gap.blocks == {} and gap.delays == {}  # three days later, after a missed day
