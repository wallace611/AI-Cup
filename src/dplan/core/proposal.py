"""The trading part of a plan: what the rules need, without sources, inferences or metadata.

The ConstraintChecker runs on the reasoning stage's decisions, before a full D-Plan exists; the
Validator runs on an assembled D-Plan. Both feed the shared rules a TradeProposal.
"""

from pydantic import BaseModel, ConfigDict

from dplan.models import Decision, DPlan, NoTradeDecision, Order, Posture


class TradeProposal(BaseModel):
    model_config = ConfigDict(frozen=True)

    posture: Posture
    decisions: list[Decision]
    no_trade_decisions: list[NoTradeDecision]
    orders: list[Order] = []

    @classmethod
    def from_plan(cls, plan: DPlan) -> "TradeProposal":
        return cls(
            posture=plan.market_view.posture,
            decisions=plan.decisions,
            no_trade_decisions=plan.no_trade_decisions,
            orders=plan.orders,
        )
