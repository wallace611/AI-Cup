"""Day-to-day state of the quant modules (next_<module>_state.json) [code].

HOLD, TRIM, SELL and SWAP each keep their own record of what they saw: an observation episode,
a trim anchor, an exit intent. Today's run reads the state written by the previous trading
day's run and writes a new one; it never reads back its own output (a re-run of the same day
uses the same previous state, so it gives the same answer).

The trading-day index is the dates of the TEJ data (spec: "交易日索引來自輸入日資料的日期").
"""

import hashlib
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Literal, TypeVar

import pandas as pd
from pydantic import BaseModel, ConfigDict

Continuity = Literal["FIRST", "CONTINUOUS", "GAP"]


class StateError(Exception):
    """A previous state that must not be used: another team, version, or not before today."""


class ModuleState(BaseModel):
    """Common header of every module state."""

    model_config = ConfigDict(extra="forbid")

    version: str
    team_id: str
    as_of_date: date | None  # the last settled day this state describes
    usable: bool = True  # False: written when the ledger was unknown; never a valid base


S = TypeVar("S", bound=ModuleState)


def continuity(
    previous: ModuleState | None,
    *,
    as_of: date,
    team_id: str,
    version: str,
    dates: Sequence[pd.Timestamp],
) -> tuple[Continuity, int]:
    """How today's as_of follows the previous state: and how many trading days have passed.

    FIRST: no usable previous state. CONTINUOUS: the previous state is of the trading day just
    before as_of. GAP: older; the caller must not assume the days in between were healthy.
    """
    if previous is None or previous.as_of_date is None:
        return "FIRST", 0
    if previous.team_id != team_id:
        raise StateError(f"previous state is for {previous.team_id}, not {team_id}")
    if previous.version != version:
        raise StateError(f"previous state is version {previous.version}, settings are {version}")
    if not previous.usable:
        raise StateError("previous state is marked unusable; use the last valid state")
    if previous.as_of_date >= as_of:
        raise StateError(
            f"previous state is as of {previous.as_of_date}, not before {as_of}: "
            "never feed a run its own or a later state"
        )
    index = pd.DatetimeIndex(dates)
    elapsed = int(
        ((index > pd.Timestamp(previous.as_of_date)) & (index <= pd.Timestamp(as_of))).sum()
    )
    return ("CONTINUOUS" if elapsed == 1 else "GAP"), elapsed


def pack_sha256(pack: BaseModel) -> str:
    """Fingerprint of a DataPack, kept in each module's quality so one day's modules can be
    checked to have read the same download."""
    return hashlib.sha256(pack.model_dump_json().encode("utf-8")).hexdigest()


def save_state(state: ModuleState, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(state.model_dump_json(indent=2), encoding="utf-8")


def load_state(model: type[S], path: Path) -> S:
    return model.model_validate_json(path.read_text(encoding="utf-8"))
