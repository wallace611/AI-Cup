"""Active Share computation (both normalizations, top-15 truncation) and the holdings file."""

import json
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from dplan.core.active_share import (
    EtfHoldings,
    active_share,
    conservative_active_share,
    load_etf_holdings,
    top_n,
)


def test_identical_portfolios_have_zero_active_share() -> None:
    weights = {"2330": 0.2, "2454": 0.1, "2317": 0.05}
    assert conservative_active_share(weights, weights) == 0


def test_partial_overlap() -> None:
    ours = {"A": 0.5, "B": 0.5}
    etf = {"A": 0.5, "C": 0.5}
    # 0.5 x (|0.5-0.5| + |0.5-0| + |0-0.5|) = 0.5
    assert active_share(ours, etf, renormalize=False) == pytest.approx(0.5)


def test_disjoint_portfolios_and_the_conservative_minimum() -> None:
    ours = {"A": 0.5, "B": 0.45}  # sums to 0.95 of NAV
    etf = {"C": 0.4, "D": 0.2}  # top holdings sum to 0.6 of NAV
    nav_based = active_share(ours, etf, renormalize=False)  # 0.5 x (0.95 + 0.6)
    renormalized = active_share(ours, etf, renormalize=True)  # 0.5 x (1 + 1)
    assert nav_based == pytest.approx(0.775)
    assert renormalized == pytest.approx(1.0)
    assert conservative_active_share(ours, etf) == pytest.approx(0.775)


def test_only_top_15_count() -> None:
    ours = {f"{1000 + i}": 0.04 for i in range(20)}  # 20 equal positions
    # The ETF holds exactly our top 15 (ties broken by ticker); positions 16-20 are ignored.
    etf = {t: 0.04 for t in sorted(ours)[:15]}
    assert len(top_n(ours)) == 15
    assert conservative_active_share(ours, etf) == 0


def test_holdings_file_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "00981A_2026-10-23.json"
    data = {"code": "00981A", "as_of": "2026-10-23", "weights": {"2330": 0.095, "2454": 0.06}}
    path.write_text(json.dumps(data), encoding="utf-8")
    holdings = load_etf_holdings(path)
    assert holdings.as_of == date(2026, 10, 23)
    assert holdings.weights["2330"] == 0.095


@pytest.mark.parametrize(
    "weights",
    [{}, {"2330": 0.0}, {"2330": 1.2}, {"2330": 0.6, "2454": 0.5}],
    ids=["empty", "zero", "above_one", "sum_above_one"],
)
def test_holdings_rejects_bad_weights(weights: dict[str, float]) -> None:
    with pytest.raises(ValidationError):
        EtfHoldings(code="X", as_of=date(2026, 10, 23), weights=weights)
