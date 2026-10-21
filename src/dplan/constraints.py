"""ConstraintChecker [code]: check the decisions before a D-Plan is assembled.

It generates the orders with the official formula, simulates the portfolio at T-1 closes with
fees included, and runs every shared rule with the internal (tighter) limits. The reasoning
stage (dplan.quant.reasoning) calls it; failures come back as a structured list, and the
pipeline stops with them.
"""

from collections import Counter
from collections.abc import Collection, Mapping, Sequence

from pydantic import BaseModel, ConfigDict

from dplan.core.active_share import EtfHoldings
from dplan.core.decision_rules import DECISION_RULES
from dplan.core.limits import INTERNAL_LIMITS, Limits
from dplan.core.proposal import TradeProposal
from dplan.core.report import Finding, Severity, ValidationReport
from dplan.core.rules import PORTFOLIO_RULES, PortfolioEvaluation
from dplan.core.simulate import Simulation
from dplan.models import Decision, NoTradeDecision, PortfolioContext, Posture, Universe
from dplan.orders import generate_orders


class ConstraintResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    proposal: TradeProposal  # with the generated orders
    report: ValidationReport
    simulation: Simulation | None  # None when orders could not be generated

    @property
    def passed(self) -> bool:
        return self.report.clean

    def feedback(self) -> str:
        """Blocking violations, one per line, for the person running the pipeline."""
        return "\n".join(f"- [{f.rule_id}] {f.message}" for f in self.report.blocking())


def _reject(rule_id: str, message: str, location: str | None = None) -> Finding:
    return Finding(rule_id=rule_id, severity=Severity.REJECT, message=message, location=location)


def check_decision_refs(
    decisions: Sequence[Decision],
    no_trade_decisions: Sequence[NoTradeDecision],
    inference_ids: Collection[str],
) -> list[Finding]:
    """Decision ids are unique and every reference points to something that exists.

    The Validator checks the same on the final file (ID_FORMAT, REF_ORPHAN); catching it here
    stops the pipeline before a D-Plan is assembled.
    """
    findings = []
    dupes = sorted(i for i, n in Counter(d.decision_id for d in decisions).items() if n > 1)
    if dupes:
        findings.append(_reject("DECISION_REFS", f"duplicate decision ids {dupes}"))
    decision_ids = {d.decision_id for d in decisions}
    for i, d in enumerate(decisions):
        for ref in d.inference_refs:
            if ref not in inference_ids:
                msg = f"{d.decision_id} cites {ref}, which is not one of the given inferences"
                findings.append(_reject("DECISION_REFS", msg, f"$.decisions[{i}].inference_refs"))
        for ref in d.funding_for or []:
            if ref not in decision_ids:
                msg = f"{d.decision_id} funds {ref}, which is not one of the decisions"
                findings.append(_reject("DECISION_REFS", msg, f"$.decisions[{i}].funding_for"))
    for i, n in enumerate(no_trade_decisions):
        for ref in n.reason_refs:
            if ref not in inference_ids:
                msg = f"no_trade {n.ticker} cites {ref}, which is not one of the given inferences"
                loc = f"$.no_trade_decisions[{i}].reason_refs"
                findings.append(_reject("DECISION_REFS", msg, loc))
    return findings


def check_constraints(
    posture: Posture,
    decisions: Sequence[Decision],
    no_trade_decisions: Sequence[NoTradeDecision],
    *,
    context: PortfolioContext,
    universe: Universe,
    inference_ids: Collection[str],
    benchmarks: Sequence[EtfHoldings] | None,
    limits: Limits = INTERNAL_LIMITS,
    include_fees: bool = True,
    drift_days: Mapping[str, int] | None = None,
) -> ConstraintResult:
    """Generate orders for the decisions and check every constraint.

    `benchmarks` is required on purpose: pass the active ETF holdings, or an empty list when
    they are unavailable (reported as INFO), or None to skip Active Share explicitly.
    `drift_days` ({ticker: closes over the cap}, from dplan.drift) enables DRIFT_TRIM.

    Raises MissingPriceError / OrderGenerationError for broken input data (not LLM mistakes).
    """
    findings = check_decision_refs(decisions, no_trade_decisions, inference_ids)

    outside = sorted({d.ticker for d in decisions} - universe.tickers)
    if outside:
        findings += [
            _reject("UNIVERSE", f"{t} is not in the 150-stock universe; choose another stock")
            for t in outside
        ]
        proposal = TradeProposal(
            posture=posture, decisions=decisions, no_trade_decisions=no_trade_decisions
        )
        return ConstraintResult(
            proposal=proposal, report=ValidationReport(findings=findings), simulation=None
        )

    proposal = TradeProposal(
        posture=posture,
        decisions=decisions,
        no_trade_decisions=no_trade_decisions,
        orders=generate_orders(decisions, context),
    )
    for rule in DECISION_RULES.values():
        findings += rule(proposal)
    ev = PortfolioEvaluation.build(
        proposal,
        context,
        universe,
        limits,
        include_fees=include_fees,
        benchmarks=benchmarks,
        drift_days=drift_days,
    )
    for rule in PORTFOLIO_RULES.values():
        findings += rule(ev)
    return ConstraintResult(
        proposal=proposal, report=ValidationReport(findings=findings), simulation=ev.sim
    )
