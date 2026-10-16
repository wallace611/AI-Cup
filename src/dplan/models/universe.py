"""The 150-stock tradable universe (data/universe.json)."""

import json
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

from dplan.models.dplan import Ticker
from dplan.paths import UNIVERSE_PATH


class Stock(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ticker: Ticker
    name: str
    market: Literal["twse", "tpex"]
    sector: str
    ai_chain: str | None


class Universe(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    as_of: date
    source: str
    note: str
    ai_chain_categories: dict[str, str]
    stocks: list[Stock]

    @model_validator(mode="after")
    def _check_consistency(self) -> "Universe":
        tickers = [s.ticker for s in self.stocks]
        if len(set(tickers)) != len(tickers):
            raise ValueError("duplicate tickers in universe")
        unknown = {s.ai_chain for s in self.stocks} - set(self.ai_chain_categories) - {None}
        if unknown:
            raise ValueError(f"unknown ai_chain categories: {sorted(unknown)}")
        return self

    @property
    def tickers(self) -> frozenset[str]:
        return frozenset(s.ticker for s in self.stocks)

    def ticker_type(self) -> Any:
        """Literal of the universe tickers, for the answer schemas of the LLM stages: the JSON
        schema sent to the model lists them as an enum, so structured output cannot name a stock
        outside the universe."""
        return Literal[tuple(sorted(self.tickers))]

    def get(self, ticker: str) -> Stock:
        for stock in self.stocks:
            if stock.ticker == ticker:
                return stock
        raise KeyError(f"{ticker} is not in the universe")


def load_universe(path: Path = UNIVERSE_PATH) -> Universe:
    with path.open(encoding="utf-8") as f:
        return Universe.model_validate(json.load(f))
