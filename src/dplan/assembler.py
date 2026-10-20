"""Assembler [code]: combine the stage outputs into one D-Plan.

Steps, all deterministic:
1. Keep only what the plan really cites: inferences cited by a decision or no_trade entry,
   observations cited by market_view or a kept inference, sources cited by a kept observation.
2. Strip every source down to the fields the schema allows (drops the SourceModule's raw
   content and any other internal field).
3. Renumber each layer S1.., O1.., I1.., D1.. in input order and rewrite every reference.
4. Fill agent_metadata from the LLM calls of the run.

A reference to an id that does not exist, or a duplicate id, raises AssemblyError: that is an
upstream bug, never silently repaired.
"""

import json
import subprocess
from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import datetime
from functools import cache
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from dplan.llm.base import LLMCall
from dplan.models import (
    SCHEMA_VERSION,
    AgentMetadata,
    Decision,
    DPlan,
    Inference,
    MarketView,
    NoTradeDecision,
    Observation,
    Order,
)
from dplan.paths import DPLAN_SCHEMA_PATH, REPO_ROOT

TAIPEI = ZoneInfo("Asia/Taipei")


class AssemblyError(Exception):
    """The stage outputs cannot form a consistent plan."""


class StageOutputs(BaseModel):
    """Everything the earlier stages produced for one trade date. Ids may be arbitrary."""

    sources: list[dict[str, Any]]
    observations: list[Observation]
    market_view: MarketView
    inferences: list[Inference]
    decisions: list[Decision]
    no_trade_decisions: list[NoTradeDecision]
    orders: list[Order]


# --- Helpers -----------------------------------------------------------------------------------


def taipei_now() -> datetime:
    return datetime.now(TAIPEI).replace(microsecond=0)


def format_timestamp(moment: datetime) -> str:
    """Schema timestamp: YYYY-MM-DDTHH:MM:SS+08:00."""
    return moment.astimezone(TAIPEI).replace(microsecond=0).isoformat()


def git_code_version() -> str:
    """'git:<short hash>', with '-dirty' when the working tree has uncommitted changes.

    A dirty version cannot be reproduced at the code review, so the caller should warn.
    """

    def git(*args: str) -> str:
        result = subprocess.run(
            ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True
        )
        return result.stdout.strip()

    try:
        short_hash = git("rev-parse", "--short", "HEAD")
        dirty = bool(git("status", "--porcelain", "--untracked-files=no"))
    except (OSError, subprocess.CalledProcessError) as e:
        raise AssemblyError(f"cannot read the git version: {e}") from e
    return f"git:{short_hash}{'-dirty' if dirty else ''}"


@cache
def _allowed_source_fields() -> frozenset[str]:
    with DPLAN_SCHEMA_PATH.open(encoding="utf-8") as f:
        schema = json.load(f)
    return frozenset(schema["$defs"]["source"]["properties"])


def clean_source(source: dict[str, Any]) -> dict[str, Any]:
    """Keep only the schema's source fields, in their original order."""
    allowed = _allowed_source_fields()
    return {k: v for k, v in source.items() if k in allowed}


def _check_unique(layer: str, ids: Iterable[str | None]) -> None:
    ids = list(ids)
    if None in ids:
        raise AssemblyError(f"{layer}: an entry has no id")
    dupes = sorted(i for i, n in Counter(ids).items() if n > 1)  # type: ignore[type-var]
    if dupes:
        raise AssemblyError(f"{layer}: duplicate ids {dupes}")


def _renumber(prefix: str, ids: Sequence[str]) -> dict[str, str]:
    return {old: f"{prefix}{n}" for n, old in enumerate(ids, start=1)}


def _remap(refs: Iterable[str], mapping: dict[str, str], owner: str, layer: str) -> list[str]:
    missing = [r for r in refs if r not in mapping]
    if missing:
        raise AssemblyError(f"{owner} cites {missing}, which do not exist in {layer}")
    return [mapping[r] for r in refs]


# --- agent_metadata ----------------------------------------------------------------------------


def build_metadata(
    calls: Sequence[LLMCall],
    *,
    run_started_at: datetime,
    run_completed_at: datetime,
    code_version: str,
    no_llm_model: str | None = None,
) -> AgentMetadata:
    """One provider per plan (the schema has room for one). Several model versions of that
    provider are joined with '+'.

    A plan made without any LLM call (the quant engine without news) passes `no_llm_model`, the
    name of the code that decided; it is reported as provider "other", as the guide asks for a
    model the provider list does not cover.
    """
    if not calls and no_llm_model:
        return AgentMetadata(
            model_provider="other",
            model_version=no_llm_model,
            run_started_at=format_timestamp(run_started_at),
            run_completed_at=format_timestamp(run_completed_at),
            code_version=code_version,
        )
    if not calls:
        raise AssemblyError("no LLM calls recorded; agent_metadata needs the model used")
    providers = sorted({c.provider for c in calls})
    if len(providers) > 1:
        raise AssemblyError(f"one provider per plan, got {providers}")
    versions = "+".join(sorted({c.model_version for c in calls}))
    return AgentMetadata(
        model_provider=providers[0],  # type: ignore[arg-type]
        model_version=versions,
        run_started_at=format_timestamp(run_started_at),
        run_completed_at=format_timestamp(run_completed_at),
        code_version=code_version,
        input_tokens=sum(c.input_tokens for c in calls),
        output_tokens=sum(c.output_tokens for c in calls),
    )


# --- Assembly ----------------------------------------------------------------------------------


def assemble(
    outputs: StageOutputs,
    *,
    team_id: str,
    trade_date: str,
    metadata: AgentMetadata,
) -> DPlan:
    """Prune, clean and renumber the stage outputs into a D-Plan (not yet validated)."""
    o = outputs
    _check_unique("sources", (s.get("source_id") for s in o.sources))
    _check_unique("observations", (x.obs_id for x in o.observations))
    _check_unique("inferences", (x.inf_id for x in o.inferences))
    _check_unique("decisions", (x.decision_id for x in o.decisions))

    # 1. Keep only what is cited, top-down from decisions.
    cited_inf = {r for d in o.decisions for r in d.inference_refs}
    cited_inf |= {r for n in o.no_trade_decisions for r in n.reason_refs}
    inferences = [i for i in o.inferences if i.inf_id in cited_inf]
    cited_obs = set(o.market_view.basis_refs) | {r for i in inferences for r in i.premise_refs}
    observations = [x for x in o.observations if x.obs_id in cited_obs]
    cited_src = {r for x in observations for r in x.source_ref}
    sources = [clean_source(s) for s in o.sources if s["source_id"] in cited_src]

    # 2. New ids in input order.
    src_map = _renumber("S", [s["source_id"] for s in sources])
    obs_map = _renumber("O", [x.obs_id for x in observations])
    inf_map = _renumber("I", [i.inf_id for i in inferences])
    dec_map = _renumber("D", [d.decision_id for d in o.decisions])

    # 3. Rewrite ids and references.
    new_sources = [{**s, "source_id": src_map[s["source_id"]]} for s in sources]
    new_observations = [
        x.model_copy(
            update={
                "obs_id": obs_map[x.obs_id],
                "source_ref": _remap(x.source_ref, src_map, x.obs_id, "sources"),
            }
        )
        for x in observations
    ]
    new_market_view = o.market_view.model_copy(
        update={
            "basis_refs": _remap(o.market_view.basis_refs, obs_map, "market_view", "observations")
        }
    )
    new_inferences = [
        i.model_copy(
            update={
                "inf_id": inf_map[i.inf_id],
                "premise_refs": _remap(i.premise_refs, obs_map, i.inf_id, "observations"),
            }
        )
        for i in inferences
    ]
    new_decisions = [
        d.model_copy(
            update={
                "decision_id": dec_map[d.decision_id],
                "inference_refs": _remap(d.inference_refs, inf_map, d.decision_id, "inferences"),
                "funding_for": (
                    _remap(d.funding_for, dec_map, d.decision_id, "decisions")
                    if d.funding_for
                    else None
                ),
            }
        )
        for d in o.decisions
    ]
    new_no_trade = [
        n.model_copy(
            update={
                "reason_refs": _remap(n.reason_refs, inf_map, f"no_trade {n.ticker}", "inferences")
            }
        )
        for n in o.no_trade_decisions
    ]
    new_orders = [
        order.model_copy(
            update={
                "decision_ref": _remap(
                    [order.decision_ref], dec_map, f"order {order.ticker}", "decisions"
                )[0]
            }
        )
        for order in o.orders
    ]

    # Re-validate through the model so that schema-level limits (e.g. at most 50 sources)
    # are enforced on the assembled result, not only on the inputs.
    return DPlan.model_validate(
        {
            "schema_version": SCHEMA_VERSION,
            "doc_type": "D-Plan",
            "team_id": team_id,
            "trade_date": trade_date,
            "sources": new_sources,
            "observations": [x.model_dump() for x in new_observations],
            "market_view": new_market_view.model_dump(),
            "inferences": [x.model_dump() for x in new_inferences],
            "decisions": [x.model_dump() for x in new_decisions],
            "no_trade_decisions": [x.model_dump() for x in new_no_trade],
            "orders": [x.model_dump() for x in new_orders],
            "agent_metadata": metadata.model_dump(),
        }
    )
