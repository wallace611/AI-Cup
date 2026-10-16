"""Portfolio-level rules: they need the proposal plus the T-1 portfolio state.

Shared by the Validator (official limits, no fees, like the organizer) and the
ConstraintChecker (internal buffers, fees included). Each rule takes a PortfolioEvaluation and
returns findings. Severity mirrors how the organizer treats the problem.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from dplan.core.active_share import EtfHoldings, conservative_active_share
from dplan.core.limits import DRIFT_FORCE_DAYS, Limits
from dplan.core.proposal import TradeProposal
from dplan.core.report import Finding, Severity
from dplan.core.simulate import Simulation, simulate
from dplan.models import PortfolioContext, Universe


@dataclass(frozen=True)
class PortfolioEvaluation:
    proposal: TradeProposal
    context: PortfolioContext
    universe: Universe
    limits: Limits
    include_fees: bool
    sim: Simulation
    # None: Active Share is not checked at all. Empty: checked, but no data (reported as INFO).
    benchmarks: Sequence[EtfHoldings] | None = None
    # {ticker: consecutive T-1 closes over the official cap}; empty when unknown (Validator).
    drift_days: Mapping[str, int] = field(default_factory=dict)

    @classmethod
    def build(
        cls,
        proposal: TradeProposal,
        context: PortfolioContext,
        universe: Universe,
        limits: Limits,
        *,
        include_fees: bool,
        benchmarks: Sequence[EtfHoldings] | None = None,
        drift_days: Mapping[str, int] | None = None,
    ) -> "PortfolioEvaluation":
        sim = simulate(context, proposal.orders, include_fees=include_fees)
        return cls(
            proposal, context, universe, limits, include_fees, sim, benchmarks, drift_days or {}
        )


PortfolioRule = Callable[[PortfolioEvaluation], list[Finding]]


def _finding(rule_id: str, severity: Severity, message: str, location: str | None = None):
    return Finding(rule_id=rule_id, severity=severity, message=message, location=location)


def _pct(value: float) -> str:
    return f"{value:.2%}"


# --- Holdings and coverage ---------------------------------------------------------------------


def check_oversell(ev: PortfolioEvaluation) -> list[Finding]:
    """Never sell more shares than are held (C13: the whole plan is rejected)."""
    sold: dict[str, int] = {}
    for order in ev.proposal.orders:
        if order.side == "SELL":
            sold[order.ticker] = sold.get(order.ticker, 0) + order.shares
    findings = []
    for ticker, shares in sold.items():
        held = ev.context.holdings.get(ticker, 0)
        if shares > held:
            msg = f"sells {shares:,} shares of {ticker} but only {held:,} are held"
            findings.append(_finding("OVERSELL", Severity.REJECT, msg, "$.orders"))
    return findings


def check_action_state(ev: PortfolioEvaluation) -> list[Finding]:
    """BUY only for new positions; ADD/TRIM/SELL_ALL and no_trade only for held positions."""
    held = ev.context.holdings
    findings = []
    for i, d in enumerate(ev.proposal.decisions):
        loc = f"$.decisions[{i}].action"
        shares = held.get(d.ticker, 0)
        if d.action == "BUY" and shares > 0:
            msg = (
                f"{d.decision_id} BUY {d.ticker}, but {shares:,} shares are already held (use ADD)"
            )
            findings.append(_finding("ACTION_STATE", Severity.REJECT, msg, loc))
        elif d.action != "BUY" and shares == 0:
            msg = f"{d.decision_id} {d.action} {d.ticker}, which is not held"
            findings.append(_finding("ACTION_STATE", Severity.REJECT, msg, loc))
    for i, n in enumerate(ev.proposal.no_trade_decisions):
        if n.ticker not in held:
            msg = f"no_trade {n.ticker}, which is not held"
            loc = f"$.no_trade_decisions[{i}]"
            findings.append(_finding("ACTION_STATE", Severity.REJECT, msg, loc))
    return findings


def check_coverage(ev: PortfolioEvaluation) -> list[Finding]:
    """Every holding from yesterday appears in decisions or no_trade_decisions."""
    listed = {d.ticker for d in ev.proposal.decisions} | {
        n.ticker for n in ev.proposal.no_trade_decisions
    }
    return [
        _finding(
            "COVERAGE",
            Severity.REJECT,
            f"{ticker} is held but appears in neither decisions nor no_trade_decisions",
        )
        for ticker in sorted(ev.context.holdings)
        if ticker not in listed
    ]


def check_universe(ev: PortfolioEvaluation) -> list[Finding]:
    """Only the 150 tradable stocks may be traded or held."""
    plan = ev.proposal
    tickers = (
        {d.ticker for d in plan.decisions}
        | {n.ticker for n in plan.no_trade_decisions}
        | {o.ticker for o in plan.orders}
        | {t for t, s in ev.sim.holdings_after.items() if s > 0}
    )
    return [
        _finding("UNIVERSE", Severity.REJECT, f"{ticker} is not in the 150-stock universe")
        for ticker in sorted(tickers - ev.universe.tickers)
    ]


# --- Posture commitments (C12, C14) ------------------------------------------------------------


def check_posture_direction(ev: PortfolioEvaluation) -> list[Finding]:
    """Net order flow agrees with posture.net_exposure_intent."""
    intent = ev.proposal.posture.net_exposure_intent
    net = ev.sim.net_buy
    tolerance = ev.limits.hold_tolerance_pct * ev.sim.nav
    if intent == "increase" and net <= 0:
        msg = f"posture increase requires net buying, but net flow is {net:+,} NTD"
    elif intent == "reduce" and net >= 0:
        msg = f"posture reduce requires net selling, but net flow is {net:+,} NTD"
    elif intent == "hold" and abs(net) > tolerance:
        msg = (
            f"posture hold allows |net flow| <= {tolerance:,.0f} NTD "
            f"({_pct(ev.limits.hold_tolerance_pct)} of NAV), but net flow is {net:+,} NTD"
        )
    else:
        return []
    loc = "$.market_view.posture.net_exposure_intent"
    return [_finding("POSTURE_DIRECTION", Severity.WARN, msg, loc)]


def check_cash_target(ev: PortfolioEvaluation) -> list[Finding]:
    """Estimated cash after orders falls inside the declared target_cash_pct_range."""
    low, high = ev.proposal.posture.target_cash_pct_range
    pct = ev.sim.cash_pct
    if low <= pct <= high:
        return []
    msg = (
        f"estimated cash after orders is {_pct(pct)}, outside the declared "
        f"target_cash_pct_range [{_pct(low)}, {_pct(high)}]"
    )
    return [
        _finding("CASH_TARGET", Severity.WARN, msg, "$.market_view.posture.target_cash_pct_range")
    ]


def check_funding_gap(ev: PortfolioEvaluation) -> list[Finding]:
    """Sells marked funding_for are really needed: without them cash drops below the floor."""
    funding = sorted(d.decision_id for d in ev.proposal.decisions if d.funding_for)
    if not funding:
        return []
    remaining = [
        o for o in ev.proposal.orders if not (o.side == "SELL" and o.decision_ref in funding)
    ]
    without = simulate(ev.context, remaining, include_fees=ev.include_fees)
    low = ev.proposal.posture.target_cash_pct_range[0]
    if without.cash_pct < low:
        return []
    msg = (
        f"without the funding sells {funding}, cash would be {_pct(without.cash_pct)}, "
        f"not below the declared lower bound {_pct(low)}: there is no funding gap"
    )
    return [_finding("FUNDING_GAP", Severity.REJECT, msg, "$.decisions")]


# --- Hard portfolio limits ---------------------------------------------------------------------


def check_cash_limit(ev: PortfolioEvaluation) -> list[Finding]:
    pct = ev.sim.cash_pct
    low, high = ev.limits.min_cash_pct, ev.limits.max_cash_pct
    if low <= pct <= high:
        return []
    msg = f"estimated cash after orders is {_pct(pct)}, outside [{_pct(low)}, {_pct(high)}]"
    return [_finding("CASH_LIMIT", Severity.WARN, msg)]


def check_holding_count(ev: PortfolioEvaluation) -> list[Finding]:
    count = ev.sim.holding_count
    low, high = ev.limits.min_holdings, ev.limits.max_holdings
    if low <= count <= high:
        return []
    msg = f"{count} holdings after orders, outside [{low}, {high}]"
    return [_finding("HOLDING_COUNT", Severity.WARN, msg)]


def check_weight_limit(ev: PortfolioEvaluation) -> list[Finding]:
    """Weight caps. Exceeding a cap by buying is a warning the same day; exceeding it through
    price drift only must be fixed within 5 trading days (dplan.drift counts the days and
    DRIFT_TRIM forces the trim)."""
    bought = {o.ticker for o in ev.proposal.orders if o.side == "BUY"}
    findings = []
    for ticker, weight in sorted(ev.sim.weights_after.items()):
        cap = ev.limits.weight_cap(ticker)
        if weight <= cap:
            continue
        if ticker in bought:
            msg = f"{ticker} weight {_pct(weight)} exceeds the {_pct(cap)} cap after buying"
            findings.append(_finding("WEIGHT_LIMIT", Severity.WARN, msg))
        else:
            msg = (
                f"{ticker} weight {_pct(weight)} exceeds the {_pct(cap)} cap through price "
                "drift; it must be trimmed within 5 trading days"
            )
            findings.append(_finding("WEIGHT_LIMIT", Severity.INFO, msg))
    return findings


def check_drift_trim(ev: PortfolioEvaluation) -> list[Finding]:
    """A stock over the cap through price drift for DRIFT_FORCE_DAYS closes must be trimmed today
    to within the cap (the organizer warns on the 6th day; we act well before)."""
    findings = []
    for ticker, days in sorted(ev.drift_days.items()):
        weight = ev.sim.weights_after.get(ticker, 0.0)
        cap = ev.limits.weight_cap(ticker)
        if days >= DRIFT_FORCE_DAYS and weight > cap:
            msg = (
                f"{ticker} has closed above its cap through price drift for {days} trading days "
                f"(the organizer warns after 5); TRIM it to at most {_pct(cap)} today, "
                f"it would be {_pct(weight)}"
            )
            findings.append(_finding("DRIFT_TRIM", Severity.REJECT, msg))
    return findings


def check_active_share(ev: PortfolioEvaluation) -> list[Finding]:
    """Active Share vs every active ETF, on post-order weights (see core/active_share.py)."""
    if ev.benchmarks is None:
        return []
    if not ev.benchmarks:
        msg = "no active ETF holdings were provided; Active Share was not checked"
        return [_finding("ACTIVE_SHARE", Severity.INFO, msg)]
    ours = {t: w for t, w in ev.sim.weights_after.items() if w > 0}
    findings = []
    for etf in ev.benchmarks:
        value = conservative_active_share(ours, etf.weights)
        if value < ev.limits.min_active_share:
            severity, note = Severity.WARN, "two such days in a row can disqualify the team"
        elif value < ev.limits.active_share_alert:
            severity, note = Severity.INFO, "close to the limit"
        else:
            continue
        msg = (
            f"Active Share vs {etf.code} (holdings as of {etf.as_of}) is {_pct(value)}, "
            f"floor {_pct(ev.limits.min_active_share)}: {note}"
        )
        findings.append(_finding("ACTIVE_SHARE", severity, msg))
    return findings


PORTFOLIO_RULES: dict[str, PortfolioRule] = {
    "OVERSELL": check_oversell,
    "ACTION_STATE": check_action_state,
    "COVERAGE": check_coverage,
    "UNIVERSE": check_universe,
    "POSTURE_DIRECTION": check_posture_direction,
    "CASH_TARGET": check_cash_target,
    "FUNDING_GAP": check_funding_gap,
    "CASH_LIMIT": check_cash_limit,
    "HOLDING_COUNT": check_holding_count,
    "WEIGHT_LIMIT": check_weight_limit,
    "DRIFT_TRIM": check_drift_trim,
    "ACTIVE_SHARE": check_active_share,
}
