"""How long each holding has been over its weight cap through price drift [code].

The organizer allows 5 trading days to trim a position that grew past its cap by price moves
alone, and warns on the 6th. Every pipeline run saves runs/<date>/portfolio_context.json (the
T-1 close), so the run history tells how many consecutive closes a stock has been over the cap.
"""

from datetime import date
from pathlib import Path

from dplan.briefing import holding_weights
from dplan.context import CONTEXT_FILENAME
from dplan.core.limits import OFFICIAL_LIMITS, Limits
from dplan.market_data import previous_trading_day
from dplan.models import load_portfolio_context
from dplan.paths import RUNS_DIR


def drift_days(
    trade_date: date,
    runs_dir: Path = RUNS_DIR,
    limits: Limits = OFFICIAL_LIMITS,
    max_days: int = 10,
) -> dict[str, int]:
    """{ticker: consecutive closes over the cap, up to T-1}, for tickers over the cap at T-1.

    Counting stops at the first day without a saved context (no run that day): the history
    only knows the days we ran.
    """
    days: dict[str, int] = {}
    still_over: set[str] | None = None
    day = trade_date
    for _ in range(max_days):
        path = runs_dir / day.isoformat() / CONTEXT_FILENAME
        if not path.is_file():
            break
        weights = holding_weights(load_portfolio_context(path))
        over = {t for t, w in weights.items() if w > limits.weight_cap(t)}
        still_over = over if still_over is None else still_over & over
        if not still_over:
            break
        for ticker in still_over:
            days[ticker] = days.get(ticker, 0) + 1
        day = previous_trading_day(day)
    return days
