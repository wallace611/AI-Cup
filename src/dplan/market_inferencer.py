"""MarketInferencer [LLM]: today's market view, then stock-level inferences (CLAUDE.md §6.3).

Stage 1 asks for the market view (regime, stance, posture). Stage 2 asks for inferences with the
stage-1 view pasted in as a binding commitment. Each answer is checked in code (references
exist, cash range within limits, every holding covered) and sent back once with the problems
if it fails; see dplan.llm.checked.

Ids are assigned here (I1, I2, ...), never by the model. Each inference also records the tickers
it is about, so the DecisionModule knows what it may cite for which stock; that mapping is
internal and never enters the D-Plan.
"""

from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from dplan.briefing import (
    cash_pct,
    history_text,
    observations_text,
    portfolio_text,
    strategy_text,
    universe_text,
)
from dplan.core.limits import INTERNAL_LIMITS, Limits
from dplan.llm import LLMCall, LLMClient
from dplan.llm.checked import AnswerRejectedError, Rejection, ask_checked
from dplan.market_data import previous_trading_day
from dplan.models import (
    DPlan,
    Inference,
    MarketView,
    Observation,
    PortfolioContext,
    Posture,
    Universe,
)
from dplan.models.dplan import ExposureIntent, InfId, Regime, Stance, Ticker
from dplan.prompts import render_prompt

# Schema limits on the assembled D-Plan (D-Plan.schema_v4.3.json).
MAX_INFERENCES = 60
MAX_OBSERVATIONS = 100
MAX_PREMISES = 10  # premise_refs per inference

ATTEMPTS = 3  # per stage: the first answer plus two re-asks with the problems listed

# --- What the model is asked to return ---------------------------------------------------------


class MarketViewAnswer(BaseModel):
    """Stage 1 answer. Flat on purpose: simple schemas are followed more reliably."""

    basis_refs: list[str] = Field(description="obs_id values of market-level observations")
    logic: str = Field(min_length=20, max_length=1000, description="Traditional Chinese")
    regime: Regime
    stance: Stance
    net_exposure_intent: ExposureIntent
    cash_pct_min: float = Field(ge=0, le=0.25, description="fraction of NAV, e.g. 0.05")
    cash_pct_max: float = Field(ge=0, le=0.25, description="fraction of NAV, e.g. 0.12")
    counter_evidence: str | None = Field(max_length=500, description="Traditional Chinese")


class StockInference(BaseModel):
    tickers: list[str] = Field(min_length=1, description="4-digit codes from the universe")
    premise_refs: list[str] = Field(
        min_length=1, max_length=MAX_PREMISES, description="obs_id values"
    )
    logic: str = Field(min_length=20, max_length=1000, description="Traditional Chinese")
    conclusion: str = Field(max_length=300, description="direction, Traditional Chinese")
    counter_evidence: str | None = Field(max_length=500, description="Traditional Chinese")


class InferencesAnswer(BaseModel):
    inferences: list[StockInference]


def inferences_answer_for(universe: Universe) -> type[InferencesAnswer]:
    """InferencesAnswer whose tickers can only be universe codes (an enum in the JSON schema)."""
    item = create_model(
        "StockInference",
        __base__=StockInference,
        tickers=(list[universe.ticker_type()], Field(min_length=1, description="4-digit codes")),
    )
    return create_model("InferencesAnswer", __base__=InferencesAnswer, inferences=(list[item], ...))


# --- What the stage returns --------------------------------------------------------------------


class MarketAnalysis(BaseModel):
    """Output of the MarketInferencer, input of the DecisionModule."""

    model_config = ConfigDict(extra="forbid")

    market_view: MarketView
    inferences: list[Inference]
    inference_tickers: dict[InfId, list[Ticker]]  # internal: which stocks each inference covers
    llm_calls: list[LLMCall]
    rejected: list[Rejection] = []  # answers sent back before these passed


# --- Checks ------------------------------------------------------------------------------------


def _unknown(refs: Sequence[str], known: set[str]) -> list[str]:
    return sorted(set(refs) - known)


def check_market_view(
    answer: MarketViewAnswer,
    observations: Sequence[Observation],
    context: PortfolioContext,
    limits: Limits = INTERNAL_LIMITS,
) -> list[str]:
    problems = []
    if missing := _unknown(answer.basis_refs, {o.obs_id for o in observations}):
        problems.append(f"basis_refs cites {missing}, which are not in the observations")
    if not answer.basis_refs:
        problems.append("basis_refs is empty: cite at least one market-level observation")
    low, high = answer.cash_pct_min, answer.cash_pct_max
    if low > high:
        problems.append(f"cash_pct_min {low} is above cash_pct_max {high}")
    if low < limits.min_cash_pct or high > limits.max_cash_pct:
        problems.append(
            f"cash range [{low}, {high}] must lie within "
            f"[{limits.min_cash_pct}, {limits.max_cash_pct}]"
        )
    cash_now = cash_pct(context)
    if cash_now > limits.max_cash_pct and answer.net_exposure_intent != "increase":
        problems.append(
            f"cash is {cash_now:.2%}, above {limits.max_cash_pct:.0%}: the intent must be increase"
        )
    if cash_now < limits.min_cash_pct and answer.net_exposure_intent != "reduce":
        problems.append(
            f"cash is {cash_now:.2%}, below {limits.min_cash_pct:.0%}: the intent must be reduce"
        )
    try:
        to_market_view(answer)
    except ValidationError as e:
        problems.extend(f"{err['loc']}: {err['msg']}" for err in e.errors())
    return problems


def check_inferences(
    answer: InferencesAnswer,
    observations: Sequence[Observation],
    context: PortfolioContext,
    basis_refs: Sequence[str] = (),
) -> list[str]:
    """Universe membership needs no check: the answer schema only allows universe tickers."""
    problems = []
    if not answer.inferences:
        problems.append("no inferences were given")
    if len(answer.inferences) > MAX_INFERENCES:
        problems.append(
            f"{len(answer.inferences)} inferences; at most {MAX_INFERENCES}: merge related ones"
        )
    cited = set(basis_refs) | {ref for item in answer.inferences for ref in item.premise_refs}
    if len(cited) > MAX_OBSERVATIONS:
        problems.append(
            f"{len(cited)} observations cited in total; at most {MAX_OBSERVATIONS}: cite fewer"
        )
    known = {o.obs_id for o in observations}
    for n, item in enumerate(answer.inferences, start=1):
        if missing := _unknown(item.premise_refs, known):
            problems.append(f"inference #{n} cites {missing}, which are not in the observations")
    covered = {t for item in answer.inferences for t in item.tickers}
    if uncovered := sorted(set(context.holdings) - covered):
        problems.append(f"holdings {uncovered} are not covered by any inference")
    return problems


# --- Conversion to D-Plan models ---------------------------------------------------------------


def to_market_view(answer: MarketViewAnswer) -> MarketView:
    return MarketView(
        basis_refs=answer.basis_refs,
        logic=answer.logic,
        regime=answer.regime,
        stance=answer.stance,
        posture=Posture(
            net_exposure_intent=answer.net_exposure_intent,
            target_cash_pct_range=(answer.cash_pct_min, answer.cash_pct_max),
        ),
        counter_evidence=answer.counter_evidence,
    )


def market_view_text(view: MarketView) -> str:
    low, high = view.posture.target_cash_pct_range
    return "\n".join(
        [
            f"regime: {view.regime} | stance: {view.stance}",
            f"net_exposure_intent: {view.posture.net_exposure_intent} | "
            f"cash after orders must be within {low:.0%} to {high:.0%} of NAV",
            f"logic: {view.logic}",
            f"counter_evidence: {view.counter_evidence or 'none'}",
        ]
    )


# --- The stage ---------------------------------------------------------------------------------


def infer_market(
    client: LLMClient,
    *,
    observations: Sequence[Observation],
    context: PortfolioContext,
    universe: Universe,
    strategy: dict[str, Any],
    recent: Sequence[DPlan] = (),
    limits: Limits = INTERNAL_LIMITS,
) -> MarketAnalysis:
    """Run both stages. Raises AnswerRejectedError (or another LLMError) on failure."""
    common: dict[str, object] = {
        "trade_date": context.trade_date,
        "prev_date": previous_trading_day(context.trade_date),
        "strategy": strategy_text(strategy),
        "portfolio": portfolio_text(context, universe),
        "observations": observations_text(observations),
    }

    # Stage 1: market view.
    prompt = render_prompt(
        "market_view",
        **common,
        history=history_text(recent),
        cash_now=f"{cash_pct(context):.2%}",
        cash_floor=limits.min_cash_pct,
        cash_ceiling=limits.max_cash_pct,
    )
    view_answer, calls, rejected = ask_checked(
        client,
        prompt,
        MarketViewAnswer,
        lambda a: check_market_view(a, observations, context, limits),
        stage="market_view",
        attempts=ATTEMPTS,
    )
    market_view = to_market_view(view_answer)

    # Stage 2: stock inferences, bound to the stage-1 view.
    prompt = render_prompt(
        "inferences",
        **common,
        market_view=market_view_text(market_view),
        universe=universe_text(universe),
        min_candidates=limits.min_holdings,
        max_inferences=MAX_INFERENCES,
        max_premises=MAX_PREMISES,
    )
    try:
        answer, more_calls, more_rejected = ask_checked(
            client,
            prompt,
            inferences_answer_for(universe),
            lambda a: check_inferences(a, observations, context, market_view.basis_refs),
            stage="inferences",
            attempts=ATTEMPTS,
        )
    except AnswerRejectedError as e:  # keep stage-1 rejections and calls in the evidence
        e.rejected[:0], e.calls[:0] = rejected, calls
        raise

    inferences, tickers = [], {}
    for n, item in enumerate(answer.inferences, start=1):
        inf_id = f"I{n}"
        inferences.append(
            Inference(
                inf_id=inf_id,
                premise_refs=item.premise_refs,
                logic=item.logic,
                conclusion=item.conclusion,
                counter_evidence=item.counter_evidence,
            )
        )
        tickers[inf_id] = item.tickers
    return MarketAnalysis(
        market_view=market_view,
        inferences=inferences,
        inference_tickers=tickers,
        llm_calls=calls + more_calls,
        rejected=rejected + more_rejected,
    )
