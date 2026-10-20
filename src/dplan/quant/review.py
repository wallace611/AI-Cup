"""The review stage's rules [code]: what the LLM may choose for each stock, what a choice changes,
and how long it lasts. The model picks; this module decides what a pick may be and what it does.

    choice   effect                                         allowed for
    follow   do what SWAP proposes                          every planned trade
    keep     no trade                                       every holding without a planned trade
    delay    keep today's shares, sell on a later day       a TRIM or SELL_ALL that is not locked,
                                                            at most max_delay_days days in a row
    skip     do not buy it today; no buying for block_days  BUY, ADD, compliance fill, day-1 build
    less     buy preference x less_multiplier               signal buys and the day-1 build
    more     buy preference x more_multiplier               signal buys and the day-1 build
    add      + step_weight of NAV, in whole lots            healthy (HOLD) holdings, not blocked
    reduce   - step_weight of NAV, keeping one lot;         healthy (HOLD) holdings
             no buying back for block_days
    reject   no opportunity swap today                      either side of the pair

Locked (follow only): hard-risk exits and cuts back under the cap. The block days count the
decision day; a new skip or reduce restarts them. At most max_changes stocks a day may differ from
follow / keep. The parameters are in config/quant/review_module_config.json.

The choices become an Overrides for SWAP, which plans again, so every limit still holds.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import pandas as pd

from dplan.quant.config import ModuleConfig, load_review_config
from dplan.quant.state import ModuleState, continuity, load_state
from dplan.quant.swap import (
    ALLOCATION,
    COMPLIANCE_FILL,
    INITIAL_BUILD,
    OPPORTUNITY_IN,
    OPPORTUNITY_OUT,
    RISK_EXIT,
    RISK_TRIM,
    Overrides,
)

if TYPE_CHECKING:
    from dplan.quant.day import QuantPlan

Choice = Literal["follow", "keep", "delay", "skip", "less", "more", "add", "reduce", "reject"]
FOLLOW, KEEP, DELAY, SKIP, LESS, MORE, ADD, REDUCE, REJECT = (
    "follow", "keep", "delay", "skip", "less", "more", "add", "reduce", "reject",
)  # fmt: skip

REVIEW_DIR = "review"
STATE_FILENAME = "next_review_state.json"


class ReviewState(ModuleState):
    """runs/<T>/review/next_review_state.json"""

    blocks: dict[str, int] = {}  # code -> days the no-buy block still lasts, counting as_of's day
    delays: dict[str, int] = {}  # code -> days in a row its sell has been delayed


@dataclass(frozen=True)
class Carried:
    """The review's decisions of earlier days that still apply today."""

    blocks: dict[str, int] = field(default_factory=dict)  # code -> days left, counting today
    delays: dict[str, int] = field(default_factory=dict)  # consecutive delays up to yesterday


def previous_review_state(runs_dir: Path, trade_date: date) -> ReviewState | None:
    """The review state of the newest day before `trade_date` (None: no review yet)."""
    files = sorted(
        runs_dir.glob(f"*/{REVIEW_DIR}/{STATE_FILENAME}"), key=lambda p: p.parent.parent.name
    )
    earlier = [p for p in files if p.parent.parent.name < trade_date.isoformat()]
    return load_state(ReviewState, earlier[-1]) if earlier else None


def carried_review(
    previous: ReviewState | None,
    *,
    as_of: date,
    team_id: str,
    dates: pd.DatetimeIndex,
    cfg: ModuleConfig | None = None,
) -> Carried:
    """Blocks age by the trading days since the previous state; delays continue only from the
    day just before (after a missed day the count starts again)."""
    cfg = cfg or load_review_config()
    link, elapsed = continuity(
        previous, as_of=as_of, team_id=team_id, version=cfg.version, dates=dates
    )
    if previous is None or link == "FIRST":
        return Carried()
    blocks = {c: n - elapsed for c, n in previous.blocks.items() if n - elapsed > 0}
    delays = dict(previous.delays) if link == "CONTINUOUS" else {}
    return Carried(blocks, delays)


def persisted_overrides(carried: Carried) -> Overrides:
    """What applies without any new review: the blocks still running."""
    return Overrides(exclude=sorted(carried.blocks))


# --- Choices -----------------------------------------------------------------------------------


def review_codes(plan: QuantPlan) -> list[str]:
    """The stocks the review answers for: every holding and every planned trade."""
    return sorted({*plan.holdings, *(r.code for r in plan.rows)})


def options(code: str, plan: QuantPlan, cfg: ModuleConfig) -> tuple[Choice, ...]:
    """The choices allowed for one stock today."""
    row = next((r for r in plan.rows if r.code == code), None)
    if row is not None:
        if row.origin in (RISK_EXIT, RISK_TRIM):
            delayed = plan.delays.get(code, 0)
            if code in plan.locked_sells or delayed >= cfg.p("max_delay_days"):
                return (FOLLOW,)
            return (FOLLOW, DELAY)
        if row.origin in (ALLOCATION, INITIAL_BUILD):
            return (FOLLOW, LESS, MORE, SKIP)
        if row.origin == COMPLIANCE_FILL:
            return (FOLLOW, SKIP)
        if row.origin in (OPPORTUNITY_IN, OPPORTUNITY_OUT):
            return (FOLLOW, REJECT)
        return (FOLLOW,)
    shares = plan.holdings.get(code, 0)
    healthy = plan.stocks[code].statuses.get("hold") == "HOLD" and shares and shares % 1000 == 0
    if not healthy:
        return (KEEP,)
    return (KEEP, REDUCE) if code in plan.blocked else (KEEP, ADD, REDUCE)


def changes(choices: Mapping[str, str]) -> list[str]:
    """The stocks whose choice differs from the plan."""
    return sorted(c for c, x in choices.items() if x not in (FOLLOW, KEEP))


def overrides_for(choices: Mapping[str, str], plan: QuantPlan, cfg: ModuleConfig) -> Overrides:
    """The overrides for SWAP: the running blocks plus today's choices."""
    p = cfg.parameters
    exclude, delay = set(plan.blocked), set()
    preference: dict[str, float] = {}
    add: dict[str, float] = {}
    reduce: dict[str, float] = {}
    reject = False
    for code, choice in choices.items():
        if choice == SKIP:
            exclude.add(code)
        elif choice == LESS:
            preference[code] = p["less_multiplier"]
        elif choice == MORE:
            preference[code] = p["more_multiplier"]
        elif choice == DELAY:
            delay.add(code)
        elif choice == ADD:
            add[code] = p["step_weight"]
        elif choice == REDUCE:
            reduce[code] = p["step_weight"]
        elif choice == REJECT:
            reject = True
    return Overrides(
        exclude=sorted(exclude), delay=sorted(delay), preference=preference,
        add=add, reduce=reduce, reject_swap=reject,
    )  # fmt: skip


def next_review_state(
    plan: QuantPlan, choices: Mapping[str, str], *, team_id: str, cfg: ModuleConfig
) -> ReviewState:
    """Tomorrow's `previous`: the running blocks, today's new ones, and today's delays."""
    blocks = dict(plan.blocked)
    for code, choice in choices.items():
        if choice in (SKIP, REDUCE):
            blocks[code] = cfg.p("block_days")
    delays = {c: plan.delays.get(c, 0) + 1 for c, choice in choices.items() if choice == DELAY}
    return ReviewState(
        version=cfg.version, team_id=team_id, as_of_date=plan.as_of, blocks=blocks, delays=delays
    )
