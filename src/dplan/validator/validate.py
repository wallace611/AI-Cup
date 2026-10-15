"""Validator entry points: run every stage and collect findings into one report."""

import json
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from dplan.core.active_share import EtfHoldings
from dplan.core.decision_rules import DECISION_RULES
from dplan.core.limits import OFFICIAL_LIMITS
from dplan.core.proposal import TradeProposal
from dplan.core.report import Finding, Severity, ValidationReport
from dplan.core.rules import PORTFOLIO_RULES, PortfolioEvaluation, PortfolioRule
from dplan.core.simulate import require_prices
from dplan.models import DPlan, PortfolioContext, Universe, load_universe
from dplan.validator.doc_rules import DOC_RULES, check_filename
from dplan.validator.formula import check_order_formula
from dplan.validator.schema_check import check_schema

VALIDATOR_PORTFOLIO_RULES: dict[str, PortfolioRule] = {
    "ORDER_FORMULA": check_order_formula,
    **PORTFOLIO_RULES,
}


def _json_path(loc: tuple[int | str, ...]) -> str:
    """Pydantic error location -> JSONPath in the same style as jsonschema ($.orders[0].shares)."""
    path = "$"
    for part in loc:
        path += f"[{part}]" if isinstance(part, int) else f".{part}"
    return path


def validate(
    raw: dict[str, Any],
    *,
    filename: str | None = None,
    context: PortfolioContext | None = None,
    universe: Universe | None = None,
    benchmarks: Sequence[EtfHoldings] | None = None,
    skip: Collection[str] = (),
) -> ValidationReport:
    """Validate a D-Plan given as a parsed JSON dict.

    Stages: JSON Schema, model parsing, document rules, then portfolio rules. If the plan cannot
    be parsed into a DPlan, later stages are skipped. Portfolio rules run only when `context`
    (the T-1 portfolio state) is given, with the official limits and no fees, like the
    organizer's on-receipt check. Active Share runs only when `benchmarks` is given (an
    empty list reports that no data was available). `skip` lists rule ids to leave out.

    Raises MissingPriceError if `context` lacks a T-1 close for a held, decided or traded
    ticker: that is a broken input, not a defect of the plan.
    """
    findings: list[Finding] = []
    if "SCHEMA" not in skip:
        findings += check_schema(raw)

    try:
        plan = DPlan.model_validate(raw)
    except ValidationError as e:
        if not findings:  # the schema stage normally explains the failure already
            findings += [
                Finding(
                    rule_id="MODEL",
                    severity=Severity.REJECT,
                    message=err["msg"],
                    location=_json_path(err["loc"]),
                )
                for err in e.errors()
            ]
        return ValidationReport(findings=findings)

    proposal = TradeProposal.from_plan(plan)
    for rule_id, rule in DOC_RULES.items():
        if rule_id not in skip:
            findings += rule(plan)
    for rule_id, decision_rule in DECISION_RULES.items():
        if rule_id not in skip:
            findings += decision_rule(proposal)
    if filename is not None and "FILENAME" not in skip:
        findings += check_filename(plan, filename)

    if context is not None:
        require_prices(context, {d.ticker for d in plan.decisions})
        ev = PortfolioEvaluation.build(
            proposal,
            context,
            universe or load_universe(),
            OFFICIAL_LIMITS,
            include_fees=False,
            benchmarks=benchmarks,
        )
        for rule_id, rule in VALIDATOR_PORTFOLIO_RULES.items():
            if rule_id not in skip:
                findings += rule(ev)
    return ValidationReport(findings=findings)


def validate_file(
    path: Path,
    *,
    context: PortfolioContext | None = None,
    universe: Universe | None = None,
    benchmarks: Sequence[EtfHoldings] | None = None,
    skip: Collection[str] = (),
) -> ValidationReport:
    """Validate a D-Plan file, including its file name."""
    try:
        with path.open(encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        finding = Finding(rule_id="JSON", severity=Severity.REJECT, message=str(e))
        return ValidationReport(findings=[finding])
    if not isinstance(raw, dict):
        finding = Finding(
            rule_id="JSON", severity=Severity.REJECT, message="top level must be an object"
        )
        return ValidationReport(findings=[finding])
    return validate(
        raw,
        filename=path.name,
        context=context,
        universe=universe,
        benchmarks=benchmarks,
        skip=skip,
    )
