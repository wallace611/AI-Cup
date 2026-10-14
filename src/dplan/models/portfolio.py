"""Portfolio state needed to evaluate a D-Plan's orders (holdings, cash, T-1 prices)."""

import json
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from dplan.models.dplan import Ticker


class PortfolioContext(BaseModel):
    """Settled state after T-1 close, against which the orders for `trade_date` are evaluated.

    Money is in NTD as int. `prev_close` must cover every held ticker and every ticker traded
    in the plan; a missing price is an error for the caller, never silently defaulted.
    Cash is not bounded here: a negative ledger cash is a violation to report, not bad input.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    trade_date: date
    prev_nav: int = Field(gt=0)
    cash: int
    holdings: dict[Ticker, int] = Field(default_factory=dict)
    prev_close: dict[Ticker, float] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_positive(self) -> "PortfolioContext":
        bad_shares = {t: s for t, s in self.holdings.items() if s <= 0}
        if bad_shares:
            raise ValueError(f"holdings must have positive share counts: {bad_shares}")
        bad_prices = {t: p for t, p in self.prev_close.items() if p <= 0}
        if bad_prices:
            raise ValueError(f"prev_close must be positive: {bad_prices}")
        return self


def load_portfolio_context(path: Path) -> PortfolioContext:
    with path.open(encoding="utf-8") as f:
        return PortfolioContext.model_validate(json.load(f))
