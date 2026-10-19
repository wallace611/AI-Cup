"""The fixed 106-stock research pool and its 12 primary groups (data/buy_universe_106.csv).

This is where the quant models look for stocks. It is a subset of the official 150-stock
universe (data/universe.json), which still decides what may legally be traded.
"""

import csv
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from dplan.paths import REPO_ROOT

POOL_PATH = REPO_ROOT / "data" / "buy_universe_106.csv"


@dataclass(frozen=True)
class ResearchPool:
    group_of: dict[str, int]  # code -> group_id; every stock in exactly one group
    group_names: dict[int, str]
    names: dict[str, str]  # code -> source_name

    @property
    def codes(self) -> list[str]:
        return sorted(self.group_of)

    def groups(self) -> pd.Series:
        """code -> group_id, for pandas group-wise work."""
        return pd.Series(self.group_of, name="group_id").sort_index()

    def members(self, group_id: int) -> list[str]:
        return sorted(c for c, g in self.group_of.items() if g == group_id)


def load_pool(path: Path = POOL_PATH) -> ResearchPool:
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    group_of: dict[str, int] = {}
    group_names: dict[int, str] = {}
    names: dict[str, str] = {}
    for row in rows:
        code = row["code"].strip()
        if code in group_of:
            raise ValueError(f"{path.name}: {code} is listed twice")
        group = int(row["group_id"])
        group_of[code] = group
        names[code] = row["source_name"].strip()
        if (
            group_names.setdefault(group, row["primary_group"].strip())
            != row["primary_group"].strip()
        ):
            raise ValueError(f"{path.name}: group {group} has two names")
    return ResearchPool(group_of=group_of, group_names=group_names, names=names)
