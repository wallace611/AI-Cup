"""Review stage [LLM]: the model reads the quant plan stock by stock and chooses within the options
code allows (dplan.quant.review); code plans again with the choices and checks every rule.

The model sees the plan as the quant models wrote it (facts with their ids, what each stock gets
and why) plus the news facts, and answers per stock: a choice, the fact ids it relies on, and its
reasoning. It never writes ids, weights or shares. Each answer is checked in code:

    every stock listed exactly once, with a choice allowed for it
    at most max_changes stocks differ from follow / keep
    fact ids exist; each stock cites its own facts
    the plan made with the choices passes SWAP's batch check and the shared rules

A failing answer goes back with the problems (dplan.llm.checked), at most ATTEMPTS answers.
The accepted choices become SWAP overrides; the model's texts become the market view's text and
the reviewed stocks' inferences (dplan.quant.reasoning.Written). The posture stays with code.
"""

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, create_model

from dplan.briefing import observations_text, strategy_text
from dplan.llm import LLMCall, LLMClient
from dplan.llm.checked import Rejection, ask_checked
from dplan.models import Observation
from dplan.models.dplan import Regime, Stance
from dplan.prompts import render_prompt
from dplan.quant.config import ModuleConfig
from dplan.quant.day import Day, Planned, QuantPlan, plan_day
from dplan.quant.reasoning import (
    OBS_BREADTH,
    OBS_GROUPS,
    Written,
    WrittenInference,
    WrittenView,
    inference_text,
    stock_obs_id,
)
from dplan.quant.review import Choice, changes, options, overrides_for, review_codes
from dplan.quant.swap import Overrides

ATTEMPTS = 3
MAX_REFS = 10

CHOICE_ZH = {
    "follow": "依量化計畫執行", "keep": "續抱不動", "delay": "延後一日賣出", "skip": "今日不買",
    "less": "少買", "more": "多買", "add": "加碼", "reduce": "減碼", "reject": "放棄換股",
}  # fmt: skip
ACTION_ZH = {"BUY": "新建倉", "ADD": "加碼", "TRIM": "減碼", "SELL_ALL": "出清"}


# --- What the model is asked to return ---------------------------------------------------------


class MarketAnswer(BaseModel):
    basis_refs: list[str] = Field(description="fact ids of market facts or news")
    regime: Regime
    stance: Stance
    logic: str = Field(min_length=20, max_length=1000, description="Traditional Chinese")
    counter_evidence: str | None = Field(max_length=500)


class StockAnswer(BaseModel):
    ticker: str
    choice: Choice
    premise_refs: list[str] = Field(description="fact ids; always the stock's own fact id")
    logic: str = Field(min_length=20, max_length=1000, description="Traditional Chinese")
    counter_evidence: str | None = Field(max_length=500)


class ReviewAnswer(BaseModel):
    market: MarketAnswer
    stocks: list[StockAnswer]


def review_answer_for(codes: Sequence[str]) -> type[ReviewAnswer]:
    """The answer schema with `ticker` limited to today's stocks (an enum in the JSON schema)."""
    stock = create_model("StockAnswer", __base__=StockAnswer, ticker=(Literal[tuple(codes)], ...))
    return create_model("ReviewAnswer", __base__=ReviewAnswer, stocks=(list[stock], ...))


class ReviewResult(BaseModel):
    """runs/<T>/review.json"""

    model_config = ConfigDict(extra="forbid")

    answer: dict[str, Any]
    choices: dict[str, str]  # ticker -> choice
    overrides: Overrides
    written: Written
    llm_calls: list[LLMCall]
    rejected: list[Rejection] = []


# --- The report ----------------------------------------------------------------------------------


def stocks_text(
    plan: QuantPlan,
    universe: Any,
    cfg: ModuleConfig,
    news_by_stock: Mapping[str, Sequence[str]] | None = None,
) -> str:
    """One block per stock: fact id, weight now, the plan and its reason, the news that names
    it, the allowed choices."""
    rows = {r.code: r for r in plan.rows}
    news_by_stock = news_by_stock or {}
    blocks = []
    for code in review_codes(plan):
        s, row = plan.stocks[code], rows.get(code)
        now = s.facts.get("weight_pct", 0.0)
        if row is None:
            what = "不交易"
        else:
            what = f"{ACTION_ZH[row.action]}至 {row.target_weight:.2%}（{row.origin}）"
        logic, _, _ = inference_text(s, row, plan)
        notes = []
        if code in plan.blocked:
            notes.append(f"審查封鎖買進中，還剩 {plan.blocked[code]} 天")
        if plan.delays.get(code):
            notes.append(f"已連續延後 {plan.delays[code]} 天")
        blocks.append(
            f"- {code} {s.name}（{s.group}）| fact {stock_obs_id(code, universe)} | "
            f"now {now:.2f}% | plan: {what}\n"
            f"  models: {logic}\n"
            + (f"  note: {'；'.join(notes)}\n" if notes else "")
            + (
                f"  news naming it: {', '.join(news_by_stock[code])}\n"
                if code in news_by_stock
                else ""
            )
            + f"  choices: {', '.join(options(code, plan, cfg))}"
        )
    return "\n".join(blocks)


def news_by_stock(links: Mapping[str, Sequence[str]]) -> dict[str, list[str]]:
    """{obs_id: tickers} (the facts' direct evidence) -> {ticker: obs_ids}."""
    out: dict[str, list[str]] = {}
    for obs_id, tickers in links.items():
        for ticker in tickers:
            out.setdefault(ticker, []).append(obs_id)
    return out


def render_review_prompt(
    plan: QuantPlan,
    *,
    nav: int,
    cash_now: float,
    observations: Sequence[Observation],
    news: Sequence[Observation],
    strategy: dict[str, Any],
    universe: Any,
    cfg: ModuleConfig,
    news_links: Mapping[str, Sequence[str]] | None = None,
) -> str:
    p = cfg.parameters
    market = [o for o in observations if o.obs_id in (OBS_BREADTH, OBS_GROUPS)]
    carried = []
    if plan.blocked:
        carried.append(f"No-buy blocks still running: {plan.blocked}")
    if plan.delays:
        carried.append(f"Sells delayed on the previous days in a row: {plan.delays}")
    return render_prompt(
        "review",
        trade_date=plan.trade_date, as_of=plan.as_of, strategy=strategy_text(strategy),
        market=observations_text(market), news=observations_text(news) or "(none today)",
        nav=f"{nav:,}", cash_now=f"{cash_now:.2%}", holdings_now=len(plan.holdings),
        holdings_after=plan.holdings_after, cash_after=f"{plan.cash_after:.2%}",
        net_flow=f"{plan.net_exposure:+.2%}", intent=plan.intent,
        carried="\n".join(carried),
        stocks=stocks_text(plan, universe, cfg, news_by_stock(news_links or {})),
        max_delay=p["max_delay_days"], block_days=p["block_days"],
        less_x=p["less_multiplier"], more_x=p["more_multiplier"],
        step=f"{p['step_weight']:.0%}", max_changes=p["max_changes"],
    )  # fmt: skip


# --- Checks --------------------------------------------------------------------------------------


def check_answer(
    answer: ReviewAnswer,
    plan: QuantPlan,
    *,
    fact_ids: set[str],
    universe: Any,
    cfg: ModuleConfig,
) -> list[str]:
    """Problems with the answer itself (not yet the plan it makes)."""
    problems = []
    codes = review_codes(plan)
    seen = [s.ticker for s in answer.stocks]
    missing = sorted(set(codes) - set(seen))
    if missing:
        problems.append(f"stocks without a choice: {missing}")
    twice = sorted({c for c in seen if seen.count(c) > 1})
    if twice:
        problems.append(f"stocks listed more than once: {twice}")
    for s in answer.stocks:
        allowed = options(s.ticker, plan, cfg)
        if s.choice not in allowed:
            problems.append(
                f"{s.ticker}: choice {s.choice!r} is not allowed; choose from {allowed}"
            )
        own = stock_obs_id(s.ticker, universe)
        if own not in s.premise_refs:
            problems.append(f"{s.ticker}: premise_refs must include its own fact id {own}")
        unknown = sorted(set(s.premise_refs) - fact_ids)
        if unknown:
            problems.append(f"{s.ticker}: unknown fact ids {unknown}")
        if len(s.premise_refs) > MAX_REFS:
            problems.append(f"{s.ticker}: at most {MAX_REFS} premise_refs")
    m = answer.market
    unknown = sorted(set(m.basis_refs) - fact_ids)
    if not m.basis_refs or unknown or len(m.basis_refs) > MAX_REFS:
        problems.append(f"market.basis_refs: 1 to {MAX_REFS} known fact ids (unknown: {unknown})")
    changed = changes({s.ticker: s.choice for s in answer.stocks})
    if len(changed) > cfg.p("max_changes"):
        problems.append(
            f"{len(changed)} stocks differ from follow/keep ({changed}); "
            f"at most {cfg.p('max_changes')}"
        )
    return problems


def plan_problems(planned: Planned) -> list[str]:
    """Why the plan made with the choices cannot be used, in words for the model."""
    found = planned.plan.problems + planned.plan.findings
    if not found:
        return []
    return [f"[PLAN] with these choices the plan breaks a rule: {'; '.join(found)}"]


def written_from(answer: ReviewAnswer) -> Written:
    m = answer.market
    return Written(
        market=WrittenView(
            basis_refs=m.basis_refs, regime=m.regime, stance=m.stance, logic=m.logic,
            counter_evidence=m.counter_evidence,
        ),
        stocks={
            s.ticker: WrittenInference(
                premise_refs=s.premise_refs, logic=s.logic, counter_evidence=s.counter_evidence,
                conclusion=CHOICE_ZH[s.choice],
            )
            for s in answer.stocks
        },
    )  # fmt: skip


# --- The stage ---------------------------------------------------------------------------------


def review_plan(
    client: LLMClient,
    day: Day,
    plan: QuantPlan,
    *,
    observations: Sequence[Observation],
    news: Sequence[Observation],
    strategy: dict[str, Any],
    cfg: ModuleConfig,
    news_links: Mapping[str, Sequence[str]] | None = None,
) -> tuple[ReviewResult, Planned]:
    """Ask, check, plan again with the choices; the accepted result and its plan.

    `plan` is the quant stage's plan for `day`; `observations` its facts
    (dplan.quant.reasoning.quant_observations); `news` the news facts (possibly empty).
    Raises AnswerRejectedError when no answer passes within ATTEMPTS.
    """
    universe = day.universe
    fact_ids = {o.obs_id for o in [*observations, *news]}
    prompt = render_review_prompt(
        plan, nav=day.context.prev_nav, cash_now=day.context.cash / day.context.prev_nav,
        observations=observations, news=news, strategy=strategy, universe=universe, cfg=cfg,
        news_links=news_links,
    )  # fmt: skip
    accepted: dict[str, Planned] = {}

    def check(answer: ReviewAnswer) -> list[str]:
        problems = check_answer(answer, plan, fact_ids=fact_ids, universe=universe, cfg=cfg)
        if problems:
            return problems
        choices = {s.ticker: s.choice for s in answer.stocks}
        planned = plan_day(day, overrides_for(choices, plan, cfg))
        accepted["plan"] = planned
        return plan_problems(planned)

    answer, calls, rejected = ask_checked(
        client, prompt, review_answer_for(review_codes(plan)), check,
        stage="review", attempts=ATTEMPTS,
    )  # fmt: skip
    choices = {s.ticker: s.choice for s in answer.stocks}
    result = ReviewResult(
        answer=answer.model_dump(), choices=choices, overrides=overrides_for(choices, plan, cfg),
        written=written_from(answer), llm_calls=calls, rejected=rejected,
    )  # fmt: skip
    return result, accepted["plan"]
