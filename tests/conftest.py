import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from dplan.models import PortfolioContext, load_universe

FIXTURES = Path(__file__).parent / "fixtures"
TEAM_042 = FIXTURES / "D-Plan_TEAM_042_2026-10-27.json"
TEAM_043 = FIXTURES / "D-Plan_TEAM_043_2026-10-27.json"


def read_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture
def raw_042() -> dict[str, Any]:
    return read_json(TEAM_042)


@pytest.fixture
def raw_043() -> dict[str, Any]:
    return read_json(TEAM_043)


# --- Synthetic compliant portfolio -------------------------------------------------------------
# NAV 1,000,000,000; 25 stocks at 100 NTD x 380,000 shares = 3.8% each; cash 50,000,000 = 5%.

NAV = 1_000_000_000
PRICE = 100.0
_CANDIDATES = sorted(load_universe().tickers - {"2330"})
HELD = _CANDIDATES[:25]
NEW = _CANDIDATES[25]  # a universe stock we do not hold


def make_context(**overrides: Any) -> PortfolioContext:
    fields: dict[str, Any] = {
        "trade_date": date(2026, 10, 27),
        "prev_nav": NAV,
        "cash": 50_000_000,
        "holdings": {t: 380_000 for t in HELD},
        "prev_close": {t: PRICE for t in [*HELD, NEW]},
    }
    fields.update(overrides)
    return PortfolioContext(**fields)
