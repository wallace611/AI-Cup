"""Hard limits of the competition, and the tighter internal buffers we plan against."""

from dataclasses import dataclass

TSMC = "2330"


@dataclass(frozen=True)
class Limits:
    min_holdings: int
    max_holdings: int
    max_weight: float
    max_weight_tsmc: float
    min_cash_pct: float
    max_cash_pct: float
    hold_tolerance_pct: float  # posture `hold`: |net buy - net sell| <= this share of NAV
    min_active_share: float = 0.15  # below this vs any active ETF: blocking
    active_share_alert: float = 0.25  # below this: informational alert only

    def weight_cap(self, ticker: str) -> float:
        return self.max_weight_tsmc if ticker == TSMC else self.max_weight


# Official rules (比賽辦法 §六(八)(九), schema C12 default tolerance). Used by the Validator.
OFFICIAL_LIMITS = Limits(
    min_holdings=20,
    max_holdings=30,
    max_weight=0.10,
    max_weight_tsmc=0.25,
    min_cash_pct=0.0,
    max_cash_pct=0.25,
    hold_tolerance_pct=0.02,
)

# Internal limits (CLAUDE.md §6.5), the one set every planning module uses: the ConstraintChecker,
# and the quant modules (TRIM cuts an overweight stock to its internal cap, SWAP never buys above
# it, every batch keeps at least 2% cash). Share counts are exact, so the holding count needs no
# margin; weights move with the T-day VWAP fills, so the caps keep 0.5%. The cash ceiling is the
# official one: SWAP aims at 15% and tops a plan up to 22% at most (compliance_cash_ratio).
INTERNAL_LIMITS = Limits(
    min_holdings=20,
    max_holdings=30,
    max_weight=0.095,
    max_weight_tsmc=0.245,
    min_cash_pct=0.02,
    max_cash_pct=0.25,
    hold_tolerance_pct=0.02,
)

# Overweight through price drift must be fixed within 5 trading days (比賽辦法 §六(十四) 註3).
# We force a TRIM once a stock has closed above the official cap this many days in a row.
DRIFT_FORCE_DAYS = 3
