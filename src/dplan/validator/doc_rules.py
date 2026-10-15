"""Stage 3: document-level rules, which need nothing but the D-Plan itself.

Only rules that look at the whole document (ids, references, timestamps, file name) live here.
Rules on decisions and orders are shared with the ConstraintChecker, see core/decision_rules.py.

Each rule takes a parsed DPlan and returns findings. Rules never raise on malformed input that
the schema stage already reports (e.g. a source timestamp without a timezone); they skip it.
"""

from collections import Counter
from collections.abc import Callable, Iterable
from datetime import datetime

from dplan.core.report import Finding, Severity
from dplan.models import DPlan, parse_timestamp

DocRule = Callable[[DPlan], list[Finding]]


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


# --- TIME_LOOKAHEAD ---------------------------------------------------------------------------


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
    "TIME_LOOKAHEAD": check_time_lookahead,
}


def check_filename(plan: DPlan, filename: str) -> list[Finding]:
    if filename == plan.filename:
        return []
    msg = f"file name {filename!r} should be {plan.filename!r} (team_id and trade_date must match)"
    return [_reject("FILENAME", msg)]
