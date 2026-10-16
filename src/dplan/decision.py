"""DecisionModule [LLM]: decide trades from the market analysis (CLAUDE.md §6.4).

The model answers per ticker (action, target weight, which inferences it rests on). Code then
assigns the decision ids, turns `funding_for` tickers into decision ids, and runs the
ConstraintChecker. Any violation goes back to the model with the reasons, up to 3 retries
(dplan.llm.checked). The model never computes shares: orders come from the official formula.
"""

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from dplan.briefing import cash_pct, holding_weights, strategy_text
from dplan.constraints import ConstraintResult, check_constraints
from dplan.core.active_share import EtfHoldings
from dplan.core.limits import DRIFT_FORCE_DAYS, INTERNAL_LIMITS, Limits
from dplan.llm import LLMCall, LLMClient
from dplan.llm.checked import Rejection, ask_checked
from dplan.market_data import previous_trading_day
from dplan.market_inferencer import MarketAnalysis, market_view_text
from dplan.models import Decision, NoTradeDecision, PortfolioContext, Posture, Universe
from dplan.prompts import render_prompt

MAX_RETRIES = 3
FEE_BUFFER_PCT = 0.001  # NAV share kept aside for fees and tax when sizing the net-buying budget
FLOW_RULES = {"CASH_TARGET", "CASH_LIMIT", "POSTURE_DIRECTION"}  # answered with a [BUDGET] hint

# --- What the model is asked to return ---------------------------------------------------------


class DecisionItem(BaseModel):
    ticker: str = Field(description="4-digit code")
    action: Literal["BUY", "ADD", "TRIM", "SELL_ALL"]
    target_weight: float = Field(ge=0, le=0.25, description="fraction of NAV after the trade")
    inference_refs: list[str] = Field(min_length=1, max_length=8, description="inf_id values")
    funding_for: list[str] = Field(
        default_factory=list,
        max_length=5,  # the D-Plan schema allows at most 5
        description="only on TRIM/SELL_ALL done to pay for buys: tickers of those BUY/ADD items "
        "(at most 5)",
    )


class NoTradeItem(BaseModel):
    ticker: str = Field(description="4-digit code of a current holding left unchanged")
    reason_refs: list[str] = Field(min_length=1, max_length=5, description="inf_id values")


class DecisionAnswer(BaseModel):
    decisions: list[DecisionItem]
    no_trade: list[NoTradeItem]


def decision_answer_for(universe: Universe) -> type[DecisionAnswer]:
    """DecisionAnswer whose tickers can only be universe codes (an enum in the JSON schema)."""
    code = universe.ticker_type()
    item = create_model(
        "DecisionItem",
        __base__=DecisionItem,
        ticker=(code, Field(description="4-digit code")),
        funding_for=(list[code], DecisionItem.model_fields["funding_for"]),
    )
    no_trade = create_model(
        "NoTradeItem",
        __base__=NoTradeItem,
        ticker=(code, Field(description="4-digit code of a current holding left unchanged")),
    )
    return create_model(
        "DecisionAnswer", __base__=DecisionAnswer, decisions=(list[item], ...),
        no_trade=(list[no_trade], ...),
    )  # fmt: skip


# --- What the stage returns --------------------------------------------------------------------


class DecisionResult(BaseModel):
    """Output of the DecisionModule: checked decisions plus their orders."""

    model_config = ConfigDict(extra="forbid")

    constraints: ConstraintResult  # proposal (decisions, no_trade, orders), report, simulation
    llm_calls: list[LLMCall]
    rejected: list[Rejection] = []  # answers sent back before this one passed


# --- Net-buying budget -------------------------------------------------------------------------


def net_flow_budget(
    context: PortfolioContext, posture: Posture, limits: Limits = INTERNAL_LIMITS
) -> tuple[float, float]:
    """(least, most) net buying in NTD (buys - sells at the T-1 closes) that honours the posture.

    The model is bad at turning target weights into cash, so code gives it this range up front:
    cash after the trades must land in the declared range (with a small fee buffer), and the
    sign must match the intent (increase > 0, reduce < 0, hold within the tolerance).
    If least > most, no trade can satisfy the posture.
    """
    nav, cash = context.prev_nav, context.cash
    low, high = posture.target_cash_pct_range
    most = cash - low * nav - FEE_BUFFER_PCT * nav  # buying more would push cash below `low`
    least = cash - high * nav  # buying less would leave cash above `high`
    if posture.net_exposure_intent == "increase":
        least = max(least, 0.0)
    elif posture.net_exposure_intent == "reduce":
        most = min(most, 0.0)
    else:
        tolerance = limits.hold_tolerance_pct * nav
        least, most = max(least, -tolerance), min(most, tolerance)
    return least, most


def _budget_text(context: PortfolioContext, posture: Posture, limits: Limits) -> str:
    least, most = net_flow_budget(context, posture, limits)
    nav = context.prev_nav
    if least > most:
        return (
            "None: no net flow satisfies both the cash range and the intent today. Trade as "
            "little as possible; the answer will be sent back with the details."
        )
    above = "more than 0" if posture.net_exposure_intent == "increase" and least == 0 else (
        f"{least / nav:+.2%} of NAV ({least:+,.0f} NTD)"
    )  # fmt: skip
    return (
        f"Net buying = total bought - total sold, priced at the previous close.\n"
        f"It must be at least {above} and at most {most / nav:+.2%} of NAV ({most:+,.0f} NTD).\n"
        "Estimate it before answering: net buying = sum over decisions of "
        "(target_weight - current weight) x NAV. Shares are rounded down, so it comes out a "
        "little lower than this estimate."
    )


def _budget_feedback(
    net_buy: float, context: PortfolioContext, posture: Posture, limits: Limits
) -> str:
    """How far the answer's net buying is from the budget, in numbers the model can act on."""
    least, most = net_flow_budget(context, posture, limits)
    nav = context.prev_nav
    if net_buy > most:
        advice = (
            f"cut about {(net_buy - most) / nav:.2%} of NAV of buying "
            "(smaller BUY/ADD, or more TRIM/SELL_ALL)"
        )
    elif net_buy < least or (posture.net_exposure_intent == "increase" and net_buy <= 0):
        gap = max(least - net_buy, 0.0) + 0.001 * nav
        advice = f"add about {gap / nav:.2%} of NAV of buying (larger BUY/ADD, or fewer sells)"
    else:
        advice = "the net flow is inside the budget; leave a little more cash for fees"
    return (
        f"[BUDGET] your trades buy {net_buy / nav:+.2%} of NAV net ({net_buy:+,.0f} NTD); "
        f"allowed {least / nav:+.2%} to {most / nav:+.2%}: {advice}"
    )


# --- Conversion and checks ---------------------------------------------------------------------


def _errors(error: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())


def to_decisions(
    answer: DecisionAnswer,
) -> tuple[list[Decision], list[NoTradeDecision], list[str]]:
    """Assign D1, D2, ... in answer order and map funding_for tickers to those ids.

    Converts what it can and returns the problems with the rest, so that the other checks still
    run and the model hears about every problem at once: a repeated stock keeps its first item,
    unknown funding_for tickers are dropped, and an item that is still invalid is left out.
    """
    problems: list[str] = []
    ids: dict[str, str] = {}
    items = []
    for item in answer.decisions:
        if item.ticker in ids:
            problems.append(f"{item.ticker} has more than one decision; give one per stock")
            continue
        ids[item.ticker] = f"D{len(ids) + 1}"
        items.append(item)
    decisions = []
    for item in items:
        unknown = [t for t in item.funding_for if t not in ids]
        if unknown:
            problems.append(
                f"{item.ticker} funding_for names {unknown}, which have no BUY/ADD decision"
            )
        try:
            decisions.append(
                Decision(
                    decision_id=ids[item.ticker],
                    ticker=item.ticker,
                    action=item.action,
                    target_weight=item.target_weight,
                    inference_refs=item.inference_refs,
                    funding_for=[ids[t] for t in item.funding_for if t in ids] or None,
                )
            )
        except ValidationError as e:
            problems.append(f"decision for {item.ticker} is invalid: {_errors(e)}")
    no_trade = []
    for n in answer.no_trade:
        try:
            no_trade.append(NoTradeDecision(ticker=n.ticker, reason_refs=n.reason_refs))
        except ValidationError as e:
            problems.append(f"no_trade for {n.ticker} is invalid: {_errors(e)}")
    return decisions, no_trade, problems


def _id_legend(decisions: Sequence[Decision]) -> str:
    pairs = ", ".join(f"{d.decision_id} = {d.action} {d.ticker}" for d in decisions)
    return f"(decision ids used below: {pairs})"


def _citation_problems(
    decisions: Sequence[Decision],
    no_trade: Sequence[NoTradeDecision],
    inference_tickers: dict[str, list[str]],
) -> list[str]:
    """A decision must cite at least one inference that is about its stock."""
    problems = []
    cited = [(d.ticker, d.inference_refs) for d in decisions]
    cited += [(n.ticker, n.reason_refs) for n in no_trade]
    for ticker, refs in cited:
        if not any(ticker in inference_tickers.get(ref, []) for ref in refs):
            problems.append(f"{ticker} cites {refs}, but none of them is about {ticker}")
    return problems


def evaluate(
    answer: DecisionAnswer,
    analysis: MarketAnalysis,
    context: PortfolioContext,
    universe: Universe,
    benchmarks: Sequence[EtfHoldings] | None,
    limits: Limits = INTERNAL_LIMITS,
    drift_days: Mapping[str, int] | None = None,
) -> tuple[list[str], ConstraintResult | None]:
    """Problems with the answer (empty when it passes) and the constraint result, if it ran."""
    decisions, no_trade, conversion = to_decisions(answer)

    unpriced = sorted({d.ticker for d in decisions} - set(context.prev_close))
    if unpriced:
        return [f"{unpriced} have no previous close (no trades); choose other stocks"], None

    result = check_constraints(
        analysis.market_view.posture,
        decisions,
        no_trade,
        context=context,
        universe=universe,
        inference_ids={i.inf_id for i in analysis.inferences},
        benchmarks=benchmarks,
        limits=limits,
        drift_days=drift_days,
    )
    problems = conversion + _citation_problems(decisions, no_trade, analysis.inference_tickers)
    problems += [f"[{f.rule_id}] {f.message}" for f in result.report.blocking()]
    if result.simulation and FLOW_RULES & {f.rule_id for f in result.report.blocking()}:
        problems.append(
            _budget_feedback(
                result.simulation.net_buy, context, analysis.market_view.posture, limits
            )
        )
    ordered = {o.decision_ref for o in result.proposal.orders}
    problems += [
        f"{d.decision_id} {d.action} {d.ticker} produces no order at target_weight "
        f"{d.target_weight} (the formula gives the current shares); move it to no_trade"
        for d in decisions
        if d.decision_id not in ordered
    ]
    if problems:
        problems.insert(0, _id_legend(decisions))
    return problems, result


# --- Prompt blocks -----------------------------------------------------------------------------


def _holdings_text(context: PortfolioContext, universe: Universe) -> str:
    weights = holding_weights(context)
    if not weights:
        return "No holdings: the portfolio is all cash."
    return "\n".join(
        f"{t} {universe.get(t).name} | {universe.get(t).ai_chain or '-'} | "
        f"weight {weights[t]:.2%} | close {context.prev_close[t]:g}"
        for t in sorted(weights, key=lambda t: weights[t], reverse=True)
    )


def _drift_text(drift_days: Mapping[str, int], context: PortfolioContext, limits: Limits) -> str:
    if not drift_days:
        return "None."
    weights = holding_weights(context)
    lines = []
    for ticker, days in sorted(drift_days.items()):
        line = f"{ticker}: weight {weights[ticker]:.2%}, over the cap for {days} trading day(s)"
        if days >= DRIFT_FORCE_DAYS:
            line += f" -> must TRIM to at most {limits.weight_cap(ticker):.0%} today"
        lines.append(line)
    return "\n".join(lines)


def _inferences_text(analysis: MarketAnalysis, universe: Universe) -> str:
    blocks = []
    for inference in analysis.inferences:
        tickers = analysis.inference_tickers[inference.inf_id]
        names = ", ".join(f"{t} {universe.get(t).name}" for t in tickers)
        blocks.append(
            f"{inference.inf_id} | about: {names}\n"
            f"  conclusion: {inference.conclusion or '-'}\n"
            f"  logic: {inference.logic}\n"
            f"  counter_evidence: {inference.counter_evidence or 'none'}"
        )
    return "\n".join(blocks)


# --- The stage ---------------------------------------------------------------------------------


def decide(
    client: LLMClient,
    *,
    analysis: MarketAnalysis,
    context: PortfolioContext,
    universe: Universe,
    strategy: dict[str, Any],
    benchmarks: Sequence[EtfHoldings] | None,
    limits: Limits = INTERNAL_LIMITS,
    drift_days: Mapping[str, int] | None = None,
) -> DecisionResult:
    """Ask for decisions until the ConstraintChecker passes them (1 try + MAX_RETRIES)."""
    low, high = analysis.market_view.posture.target_cash_pct_range
    prompt = render_prompt(
        "decision",
        trade_date=context.trade_date,
        prev_date=previous_trading_day(context.trade_date),
        strategy=strategy_text(strategy),
        market_view=market_view_text(analysis.market_view),
        nav=f"{context.prev_nav:,}",
        cash_now=f"{cash_pct(context):.2%}",
        holdings=_holdings_text(context, universe),
        inferences=_inferences_text(analysis, universe),
        cash_low=f"{low:.2%}",
        cash_high=f"{high:.2%}",
        min_holdings=limits.min_holdings,
        max_holdings=limits.max_holdings,
        max_weight=f"{limits.max_weight:.0%}",
        max_weight_tsmc=f"{limits.max_weight_tsmc:.0%}",
        hold_tolerance=f"{limits.hold_tolerance_pct:.0%}",
        drift=_drift_text(drift_days or {}, context, limits),
        budget=_budget_text(context, analysis.market_view.posture, limits),
    )
    checked: dict[str, ConstraintResult | None] = {}

    def check(answer: DecisionAnswer) -> list[str]:
        problems, checked["last"] = evaluate(
            answer, analysis, context, universe, benchmarks, limits, drift_days
        )
        return problems

    _, calls, rejected = ask_checked(
        client,
        prompt,
        decision_answer_for(universe),
        check,
        stage="decision",
        attempts=1 + MAX_RETRIES,
    )
    result = checked["last"]
    assert result is not None  # a passing answer always ran the constraint check
    return DecisionResult(constraints=result, llm_calls=calls, rejected=rejected)
