"""Plain-text blocks that the LLM stages paste into their prompts [code].

Each function renders one input (strategy, portfolio, observations, universe, recent plans) the
same way for every stage, so the prompts stay consistent and the rendering is testable.
"""

import json
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from dplan.models import DPlan, Observation, PortfolioContext, Universe, load_dplan
from dplan.paths import ETF_STRATEGY_PATH, RUNS_DIR


def load_strategy(path: Path = ETF_STRATEGY_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def strategy_text(strategy: dict[str, Any]) -> str:
    return "\n".join(
        [
            f"名稱：{strategy['name']}",
            f"主題：{strategy['theme']}",
            f"投資理念：{strategy['philosophy']}",
            f"選股因子：{'、'.join(strategy['factors'])}",
            f"風險升高時：{'、'.join(strategy['risk_off_behavior'])}",
        ]
    )


def cash_pct(context: PortfolioContext) -> float:
    return context.cash / context.prev_nav


def holding_weights(context: PortfolioContext) -> dict[str, float]:
    return {
        t: shares * context.prev_close[t] / context.prev_nav
        for t, shares in context.holdings.items()
    }


def portfolio_text(context: PortfolioContext, universe: Universe) -> str:
    lines = [
        f"NAV {context.prev_nav:,} NTD | cash {context.cash:,} ({cash_pct(context):.2%}) | "
        f"{len(context.holdings)} holdings"
    ]
    if not context.holdings:
        lines.append("No holdings: the portfolio is all cash.")
    weights = holding_weights(context)
    for ticker in sorted(weights, key=lambda t: weights[t], reverse=True):
        stock = universe.get(ticker)
        lines.append(
            f"{ticker} {stock.name} | {stock.sector} | {stock.ai_chain or '-'} | "
            f"{context.holdings[ticker]:,} shares | weight {weights[ticker]:.2%}"
        )
    return "\n".join(lines)


def observations_text(observations: Sequence[Observation]) -> str:
    return "\n".join(
        f"{o.obs_id} [{o.topic or '-'}] {o.statement} | values "
        f"{json.dumps(o.values, ensure_ascii=False)}"
        for o in observations
    )


def universe_text(universe: Universe) -> str:
    return "\n".join(
        f"{s.ticker} {s.name} | {s.market} | {s.sector} | {s.ai_chain or '-'}"
        for s in universe.stocks
    )


# --- Recent plans ------------------------------------------------------------------------------


def recent_plans(trade_date: date, n: int = 3, runs_dir: Path = RUNS_DIR) -> list[DPlan]:
    """The last `n` D-Plans written under runs/<date>/ before `trade_date`, newest first."""
    found: list[tuple[date, Path]] = []
    for path in runs_dir.glob("*/D-Plan_*.json"):
        try:
            day = date.fromisoformat(path.parent.name)
        except ValueError:
            continue  # runs/demo and other non-date folders
        if day < trade_date:
            found.append((day, path))
    found.sort(reverse=True)
    return [load_dplan(path) for _, path in found[:n]]


def history_text(plans: Sequence[DPlan]) -> str:
    if not plans:
        return "None: this is our first trading day."
    lines = []
    for plan in plans:
        view = plan.market_view
        low, high = view.posture.target_cash_pct_range
        trades = ", ".join(
            f"{d.action} {d.ticker} -> {d.target_weight:.1%}" for d in plan.decisions
        )
        lines.append(
            f"{plan.trade_date}: regime {view.regime}, stance {view.stance}, "
            f"intent {view.posture.net_exposure_intent}, cash {low:.0%}-{high:.0%}; "
            f"trades: {trades or 'none'}"
        )
    return "\n".join(lines)
