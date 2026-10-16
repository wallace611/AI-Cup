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

# Internal buffers (CLAUDE.md §6.5). Fills happen at T-day VWAP, not at the T-1 close used
# here, so we keep a margin. Used by the ConstraintChecker.
INTERNAL_LIMITS = Limits(
    min_holdings=21,
    max_holdings=29,
    max_weight=0.09,
    max_weight_tsmc=0.24,
    min_cash_pct=0.02,
    max_cash_pct=0.22,
    hold_tolerance_pct=0.02,
)

# Overweight through price drift must be fixed within 5 trading days (比賽辦法 §六(十四) 註3).
# We force a TRIM once a stock has closed above the official cap this many days in a row.
DRIFT_FORCE_DAYS = 3
