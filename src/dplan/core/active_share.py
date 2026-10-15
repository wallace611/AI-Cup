"""Active Share against the active ETFs (比賽辦法 §六(十三)).

    Active Share = 1/2 x sum |w_ours - w_etf|   over the union of both top-15 sets

The rules do not say whether weights are NAV weights or renormalized within each top-15 set,
so we compute both and use the lower (more conservative) value. Below 15% on two consecutive
trading days can get the team disqualified.
"""

import json
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict, model_validator

TOP_N = 15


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
    ours: dict[str, float], benchmark: dict[str, float], *, renormalize: bool
) -> float:
    """Active Share between the top-15 sets of two weight maps."""
    a, b = top_n(ours), top_n(benchmark)
    if renormalize:
        a, b = _renormalize(a), _renormalize(b)
    return 0.5 * sum(abs(a.get(t, 0.0) - b.get(t, 0.0)) for t in a.keys() | b.keys())


def conservative_active_share(ours: dict[str, float], benchmark: dict[str, float]) -> float:
    """The lower of the NAV-weight and renormalized variants."""
    return min(
        active_share(ours, benchmark, renormalize=False),
        active_share(ours, benchmark, renormalize=True),
    )
