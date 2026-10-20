"""Fallback plan [code]: a minimal valid no-trade D-Plan, built without any LLM.

A last resort for a day when the pipeline cannot produce a valid plan in time; a human
decides to use it (CLAUDE.md §6.10). Every holding goes to no_trade_decisions, there are no
orders, and the reference chain is the smallest one the schema accepts: the T-1 closes of our
holdings (from the given sources) -> one hold rule -> no_trade for every holding.

    python -m dplan.fallback --date 2026-10-28 --context ctx.json [--sources sources.json]

Without --sources, the cited sources are the cached T-1 quotes of TWSE / TPEx
(data/market/<T-1>.json, written by the context stage), the very closes the plan states.
"""

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from dplan.assembler import StageOutputs, assemble, format_timestamp, git_code_version, taipei_now
from dplan.core.limits import OFFICIAL_LIMITS
from dplan.market_data import DailyQuotes, previous_trading_day, quotes_path
from dplan.models import (
    AgentMetadata,
    DPlan,
    Inference,
    MarketView,
    NoTradeDecision,
    Observation,
    PortfolioContext,
    Posture,
    load_portfolio_context,
    write_dplan,
)
from dplan.paths import REPO_ROOT
from dplan.settings import load_settings

FALLBACK_MODEL = "no-llm-fallback"
CASH_BAND = 0.01  # declared cash range: current cash +/- 1 percentage point

MARKET_LOGIC = (
    "本日主流程因技術因素未能於期限內產生通過驗證之決策，依風控規則維持全部持股不動、"
    "不改變曝險，待主流程恢復後再依策略調整"
)
HOLD_LOGIC = (
    "在無法完成完整分析與驗證時不進行任何交易，以避免未經驗證之委託造成違規；"
    "現有持股依前日收盤價（O1）評價，維持不動"
)


class FallbackError(Exception):
    """A no-trade plan would itself break the rules today (e.g. day 1, all cash)."""


def _close_statement(closes: dict[str, float]) -> str:
    parts = [f"{t} {p:g}" for t, p in closes.items()]
    statement = "持股前日收盤價：" + "、".join(parts)
    return statement if len(statement) <= 500 else statement[:497] + "..."


def build_fallback_plan(
    context: PortfolioContext,
    sources: Sequence[dict[str, Any]],
    *,
    team_id: str,
    code_version: str,
    now: Callable[[], datetime] = taipei_now,
) -> DPlan:
    """No-trade plan for context.trade_date. `sources` must carry the T-1 closes it cites."""
    holdings = sorted(context.holdings)
    cash_pct = context.cash / context.prev_nav
    limits = OFFICIAL_LIMITS
    if not limits.min_holdings <= len(holdings) <= limits.max_holdings:
        raise FallbackError(
            f"holding {len(holdings)} stocks: a no-trade plan would break the "
            f"{limits.min_holdings}-{limits.max_holdings} holdings rule"
        )
    if not limits.min_cash_pct <= cash_pct <= limits.max_cash_pct:
        raise FallbackError(f"cash is {cash_pct:.2%}: a no-trade plan would break the cash rule")
    if not sources:
        raise FallbackError("at least one source (T-1 closing prices) is required")

    started = now()
    closes = {t: context.prev_close[t] for t in holdings}
    outputs = StageOutputs(
        sources=list(sources),
        observations=[
            Observation(
                obs_id="O1",
                source_ref=[s["source_id"] for s in sources][:10],  # schema: at most 10
                topic="holdings_close",
                statement=_close_statement(closes),
                values={f"close_{t}": p for t, p in closes.items()},
            )
        ],
        market_view=MarketView(
            basis_refs=["O1"],
            logic=MARKET_LOGIC,
            regime="neutral",
            stance="neutral",
            posture=Posture(
                net_exposure_intent="hold",
                target_cash_pct_range=(
                    round(max(0.0, cash_pct - CASH_BAND), 4),
                    round(min(limits.max_cash_pct, cash_pct + CASH_BAND), 4),
                ),
            ),
            counter_evidence=None,
        ),
        inferences=[
            Inference(inf_id="I1", premise_refs=["O1"], logic=HOLD_LOGIC, counter_evidence=None)
        ],
        decisions=[],
        no_trade_decisions=[NoTradeDecision(ticker=t, reason_refs=["I1"]) for t in holdings],
        orders=[],
    )
    metadata = AgentMetadata(
        model_provider="other",
        model_version=FALLBACK_MODEL,
        run_started_at=format_timestamp(started),
        run_completed_at=format_timestamp(now()),
        code_version=code_version,
    )
    return assemble(
        outputs, team_id=team_id, trade_date=context.trade_date.isoformat(), metadata=metadata
    )


def main() -> int:
    from dplan.quant.reasoning import exchange_sources
    from dplan.validator import validate_file

    parser = argparse.ArgumentParser(prog="python -m dplan.fallback")
    parser.add_argument("--date", required=True, help="trade date, YYYY-MM-DD")
    parser.add_argument("--context", type=Path, required=True, help="portfolio context JSON")
    parser.add_argument("--sources", type=Path, help="sources.json (default: the T-1 quotes)")
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]

    context = load_portfolio_context(args.context)
    if context.trade_date.isoformat() != args.date:
        print(f"context is for {context.trade_date}, not {args.date}")
        return 2
    if args.sources is not None:
        sources = json.loads(args.sources.read_text(encoding="utf-8"))
    else:
        path = quotes_path(previous_trading_day(context.trade_date))
        if not path.is_file():
            print(f"no {path}: run the context stage first, or pass --sources")
            return 2
        quotes = DailyQuotes.model_validate_json(path.read_text(encoding="utf-8"))
        sources = exchange_sources(quotes, {"twse": "S1", "tpex": "S2"})
    try:
        plan = build_fallback_plan(
            context, sources, team_id=load_settings().team_id, code_version=git_code_version()
        )
    except FallbackError as e:
        print(f"no fallback possible: {e}")
        return 2

    out = REPO_ROOT / "runs" / args.date / plan.filename
    out.parent.mkdir(parents=True, exist_ok=True)
    write_dplan(plan, out)
    report = validate_file(out, context=context)
    print(f"wrote {out}")
    print(report.summary())
    return 0 if report.clean else 2


if __name__ == "__main__":
    sys.exit(main())
