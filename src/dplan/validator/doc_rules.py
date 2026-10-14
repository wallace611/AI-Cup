"""Stage 2: document-level rules, which need nothing but the D-Plan itself.

Each rule takes a parsed DPlan and returns findings. Rules never raise on malformed input that
the schema stage already reports (e.g. a source timestamp without a timezone); they skip it.
"""

from collections import Counter
from collections.abc import Callable, Iterable
from datetime import datetime

from dplan.models import DPlan, parse_timestamp
from dplan.validator.report import Finding, Severity

DocRule = Callable[[DPlan], list[Finding]]

SIDE_FOR_ACTION = {"BUY": "BUY", "ADD": "BUY", "TRIM": "SELL", "SELL_ALL": "SELL"}


def _reject(rule_id: str, message: str, location: str | None = None) -> Finding:
    return Finding(rule_id=rule_id, severity=Severity.REJECT, message=message, location=location)


# --- ID_FORMAT ---------------------------------------------------------------------------------


def check_id_format(plan: DPlan) -> list[Finding]:
    """Each layer's ids are <prefix>1..<prefix>n, in order, unique, without leading zeros."""
    layers: list[tuple[str, str, list[str | None]]] = [
        ("sources", "S", plan.source_ids),
        ("observations", "O", [o.obs_id for o in plan.observations]),
        ("inferences", "I", [i.inf_id for i in plan.inferences]),
        ("decisions", "D", [d.decision_id for d in plan.decisions]),
    ]
    findings = []
    for layer, prefix, ids in layers:
        expected = [f"{prefix}{n}" for n in range(1, len(ids) + 1)]
        if ids == expected:
            continue
        details = []
        leading = [i for i in ids if i and i[1:].startswith("0")]
        if leading:
            details.append(f"leading zeros {leading}")
        dupes = sorted(i for i, n in Counter(ids).items() if i and n > 1)
        if dupes:
            details.append(f"duplicates {dupes}")
        detail = f" ({'; '.join(details)})" if details else ""
        findings.append(
            _reject(
                "ID_FORMAT",
                f"{layer} ids must be {prefix}1..{prefix}{len(ids)} in order{detail}; got {ids}",
                f"$.{layer}",
            )
        )
    return findings


# --- REF_ORPHAN / REF_UNUSED -------------------------------------------------------------------


def _orphans(
    refs: Iterable[str], existing: set[str], owner: str, target: str, location: str
) -> list[Finding]:
    return [
        _reject(
            "REF_ORPHAN", f"{owner} references {ref}, which does not exist in {target}", location
        )
        for ref in refs
        if ref not in existing
    ]


def check_ref_orphan(plan: DPlan) -> list[Finding]:
    """Every reference points to an id that exists in the layer above."""
    source_ids = {s for s in plan.source_ids if s}
    obs_ids = {o.obs_id for o in plan.observations}
    inf_ids = {i.inf_id for i in plan.inferences}
    decision_ids = {d.decision_id for d in plan.decisions}

    findings = []
    for i, o in enumerate(plan.observations):
        loc = f"$.observations[{i}].source_ref"
        findings += _orphans(o.source_ref, source_ids, o.obs_id, "sources", loc)
    findings += _orphans(
        plan.market_view.basis_refs,
        obs_ids,
        "market_view",
        "observations",
        "$.market_view.basis_refs",
    )
    for i, inf in enumerate(plan.inferences):
        loc = f"$.inferences[{i}].premise_refs"
        findings += _orphans(inf.premise_refs, obs_ids, inf.inf_id, "observations", loc)
    for i, d in enumerate(plan.decisions):
        loc = f"$.decisions[{i}].inference_refs"
        findings += _orphans(d.inference_refs, inf_ids, d.decision_id, "inferences", loc)
        if d.funding_for:
            loc = f"$.decisions[{i}].funding_for"
            findings += _orphans(d.funding_for, decision_ids, d.decision_id, "decisions", loc)
    for i, n in enumerate(plan.no_trade_decisions):
        loc = f"$.no_trade_decisions[{i}].reason_refs"
        owner = f"no_trade {n.ticker}"
        findings += _orphans(n.reason_refs, inf_ids, owner, "inferences", loc)
    for i, order in enumerate(plan.orders):
        loc = f"$.orders[{i}].decision_ref"
        owner = f"order {order.ticker}"
        findings += _orphans([order.decision_ref], decision_ids, owner, "decisions", loc)
    return findings


def check_ref_unused(plan: DPlan) -> list[Finding]:
    """Sources, observations and inferences that nothing references (informational only)."""
    used_sources = {ref for o in plan.observations for ref in o.source_ref}
    used_obs = set(plan.market_view.basis_refs) | {
        ref for inf in plan.inferences for ref in inf.premise_refs
    }
    used_inf = {ref for d in plan.decisions for ref in d.inference_refs} | {
        ref for n in plan.no_trade_decisions for ref in n.reason_refs
    }
    layers = [
        ("sources", [s for s in plan.source_ids if s], used_sources),
        ("observations", [o.obs_id for o in plan.observations], used_obs),
        ("inferences", [i.inf_id for i in plan.inferences], used_inf),
    ]
    return [
        Finding(
            rule_id="REF_UNUSED",
            severity=Severity.INFO,
            message=f"{item} is not referenced by any lower layer",
            location=f"$.{layer}",
        )
        for layer, ids, used in layers
        for item in ids
        if item not in used
    ]


# --- ORDER_DECISION / TICKER_DUP / ACTION_WEIGHT / FUNDING_TARGET -----------------------------


def check_order_decision(plan: DPlan) -> list[Finding]:
    """Each order matches its decision's ticker and direction; at most one order per decision."""
    decisions = {d.decision_id: d for d in plan.decisions}
    findings = []
    for i, order in enumerate(plan.orders):
        loc = f"$.orders[{i}]"
        decision = decisions.get(order.decision_ref)
        if decision is None:
            continue  # reported by REF_ORPHAN
        if order.ticker != decision.ticker:
            findings.append(
                _reject(
                    "ORDER_DECISION",
                    f"order ticker {order.ticker} differs from {decision.decision_id} "
                    f"ticker {decision.ticker}",
                    loc,
                )
            )
        expected_side = SIDE_FOR_ACTION[decision.action]
        if order.side != expected_side:
            findings.append(
                _reject(
                    "ORDER_DECISION",
                    f"order side {order.side} contradicts {decision.decision_id} action "
                    f"{decision.action} (expected {expected_side})",
                    loc,
                )
            )
    for ref, count in Counter(o.decision_ref for o in plan.orders).items():
        if count > 1:
            findings.append(
                _reject(
                    "ORDER_DECISION", f"{ref} has {count} orders; at most one allowed", "$.orders"
                )
            )
    return findings


def check_ticker_dup(plan: DPlan) -> list[Finding]:
    """A ticker appears at most once across decisions and no_trade_decisions together."""
    places: dict[str, list[str]] = {}
    for d in plan.decisions:
        places.setdefault(d.ticker, []).append(d.decision_id)
    for n in plan.no_trade_decisions:
        places.setdefault(n.ticker, []).append("no_trade")
    return [
        _reject("TICKER_DUP", f"{ticker} appears more than once: {where}")
        for ticker, where in places.items()
        if len(where) > 1
    ]


def check_action_weight(plan: DPlan) -> list[Finding]:
    """SELL_ALL targets weight 0; every other action targets a positive weight."""
    findings = []
    for i, d in enumerate(plan.decisions):
        loc = f"$.decisions[{i}].target_weight"
        if d.action == "SELL_ALL" and d.target_weight != 0:
            msg = f"{d.decision_id} SELL_ALL must have target_weight 0, got {d.target_weight}"
            findings.append(_reject("ACTION_WEIGHT", msg, loc))
        elif d.action != "SELL_ALL" and d.target_weight == 0:
            msg = f"{d.decision_id} {d.action} with target_weight 0 should be SELL_ALL"
            findings.append(_reject("ACTION_WEIGHT", msg, loc))
    return findings


def check_funding_target(plan: DPlan) -> list[Finding]:
    """funding_for is only on sells, and only points to BUY/ADD decisions."""
    decisions = {d.decision_id: d for d in plan.decisions}
    findings = []
    for i, d in enumerate(plan.decisions):
        if not d.funding_for:
            continue
        loc = f"$.decisions[{i}].funding_for"
        if d.action not in ("TRIM", "SELL_ALL"):
            msg = f"{d.decision_id} is {d.action}; funding_for is only allowed on TRIM/SELL_ALL"
            findings.append(_reject("FUNDING_TARGET", msg, loc))
        for ref in d.funding_for:
            target = decisions.get(ref)
            if target is not None and target.action not in ("BUY", "ADD"):
                msg = f"{d.decision_id} funds {ref}, which is {target.action}, not BUY/ADD"
                findings.append(_reject("FUNDING_TARGET", msg, loc))
    return findings


# --- CASH_RANGE_ORDER / TIME_LOOKAHEAD ---------------------------------------------------------


def check_cash_range_order(plan: DPlan) -> list[Finding]:
    low, high = plan.market_view.posture.target_cash_pct_range
    if low <= high:
        return []
    msg = f"target_cash_pct_range lower bound {low} exceeds upper bound {high}"
    return [_reject("CASH_RANGE_ORDER", msg, "$.market_view.posture.target_cash_pct_range")]


def _try_parse(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = parse_timestamp(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def check_time_lookahead(plan: DPlan) -> list[Finding]:
    """No source time is later than run_completed_at, and the run starts before it completes."""
    meta = plan.agent_metadata
    completed = parse_timestamp(meta.run_completed_at)
    findings = []
    if parse_timestamp(meta.run_started_at) > completed:
        msg = f"run_started_at {meta.run_started_at} is after run_completed_at"
        findings.append(_reject("TIME_LOOKAHEAD", msg, "$.agent_metadata"))
    for i, source in enumerate(plan.sources):
        for key in ("content_as_of", "published_at", "fetched_at"):
            when = _try_parse(source.get(key))
            if when is not None and when > completed:
                msg = (
                    f"{source.get('source_id')} {key} {source[key]} is after "
                    f"run_completed_at {meta.run_completed_at}"
                )
                findings.append(_reject("TIME_LOOKAHEAD", msg, f"$.sources[{i}].{key}"))
    return findings


# --- Registry ----------------------------------------------------------------------------------

DOC_RULES: dict[str, DocRule] = {
    "ID_FORMAT": check_id_format,
    "REF_ORPHAN": check_ref_orphan,
    "REF_UNUSED": check_ref_unused,
    "ORDER_DECISION": check_order_decision,
    "TICKER_DUP": check_ticker_dup,
    "ACTION_WEIGHT": check_action_weight,
    "FUNDING_TARGET": check_funding_target,
    "CASH_RANGE_ORDER": check_cash_range_order,
    "TIME_LOOKAHEAD": check_time_lookahead,
}


def check_filename(plan: DPlan, filename: str) -> list[Finding]:
    if filename == plan.filename:
        return []
    msg = f"file name {filename!r} should be {plan.filename!r} (team_id and trade_date must match)"
    return [_reject("FILENAME", msg)]
