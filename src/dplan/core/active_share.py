"""Active Share against the active ETFs (比賽辦法 §六(十三)).

    Active Share = 1/2 x sum |w_ours - w_etf|   over the union of both top-15 sets

The rules PDF says top 15; the organizer's answer of 2026-10-16 says each ETF is checked
separately against its "前十大持股及權重" published that day. The weight normalization is not
specified either. So we compute top 10 and top 15, with NAV weights and renormalized weights,
and use the lowest (most conservative) value. Below 15% on two consecutive trading days can get
the team disqualified.
"""

import json
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict, model_validator

TOP_N = 15
TOP_N_VARIANTS = (10, 15)  # rules PDF: 15; organizer's answer (2026-10-16): 10


class EtfHoldings(BaseModel):
    """Top holdings of one active ETF, as fractions of the ETF's NAV.

    File format (data/active_etfs/<code>_<as_of>.json):
        {"code": "00981A", "as_of": "2026-10-23", "weights": {"2330": 0.095, ...}}
    Non-Taiwan tickers may appear; they simply never match ours.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str
    as_of: date
    weights: dict[str, float]

    @model_validator(mode="after")
    def _check_weights(self) -> "EtfHoldings":
        if not self.weights:
            raise ValueError(f"{self.code}: no holdings")
        if any(not 0 < w <= 1 for w in self.weights.values()):
            raise ValueError(f"{self.code}: weights must be in (0, 1]")
        if sum(self.weights.values()) > 1 + 1e-6:
            raise ValueError(f"{self.code}: weights sum above 1")
        return self


def load_etf_holdings(path: Path) -> EtfHoldings:
    with path.open(encoding="utf-8") as f:
        return EtfHoldings.model_validate(json.load(f))


def top_n(weights: dict[str, float], n: int = TOP_N) -> dict[str, float]:
    """The n largest positive weights (ties broken by ticker, for determinism)."""
    ranked = sorted(((t, w) for t, w in weights.items() if w > 0), key=lambda tw: (-tw[1], tw[0]))
    return dict(ranked[:n])


def _renormalize(weights: dict[str, float]) -> dict[str, float]:
    total = sum(weights.values())
    return {t: w / total for t, w in weights.items()} if total > 0 else weights


def active_share(
    ours: dict[str, float], benchmark: dict[str, float], *, renormalize: bool, n: int = TOP_N
) -> float:
    """Active Share between the top-n sets of two weight maps."""
    a, b = top_n(ours, n), top_n(benchmark, n)
    if renormalize:
        a, b = _renormalize(a), _renormalize(b)
    return 0.5 * sum(abs(a.get(t, 0.0) - b.get(t, 0.0)) for t in a.keys() | b.keys())


def conservative_active_share(ours: dict[str, float], benchmark: dict[str, float]) -> float:
    """The lowest over top 10 / top 15 and NAV-weight / renormalized variants."""
    return min(
        active_share(ours, benchmark, renormalize=renormalize, n=n)
        for n in TOP_N_VARIANTS
        for renormalize in (False, True)
    )
