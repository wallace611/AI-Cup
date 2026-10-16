"""Assembler: pruning, source cleaning, renumbering, metadata."""

import copy
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from conftest import TEAM_042
from dplan.assembler import (
    AssemblyError,
    LLMCall,
    StageOutputs,
    assemble,
    build_metadata,
    clean_source,
    git_code_version,
)
from dplan.models import SCHEMA_VERSION, DPlan, dump_dplan, load_dplan, load_portfolio_context
from dplan.validator import validate

FIXTURE_CONTEXT = Path(__file__).parent / "fixtures" / "context_2026-10-28.json"
TAIPEI = ZoneInfo("Asia/Taipei")


def outputs_of(raw: dict[str, Any]) -> StageOutputs:
    return StageOutputs.model_validate({k: raw[k] for k in StageOutputs.model_fields})


def assemble_like(raw: dict[str, Any], template: DPlan) -> DPlan:
    return assemble(
        outputs_of(raw),
        team_id=template.team_id,
        trade_date=template.trade_date,
        metadata=template.agent_metadata,
    )


def messy(raw_042: dict[str, Any]) -> dict[str, Any]:
    """TEAM_042 with scrambled ids, internal source fields and an uncited chain."""
    raw = copy.deepcopy(raw_042)
    s = {f"S{i}": f"S{i * 7}" for i in range(1, 6)}  # S1 -> S7, S2 -> S14, ...
    o = {f"O{i}": f"O{20 - i}" for i in range(1, 6)}  # O1 -> O19, ...
    inf = {"I1": "I30", "I2": "I12", "I3": "I5"}
    d = {"D1": "D9", "D2": "D4"}
    for src in raw["sources"]:
        src["source_id"] = s[src["source_id"]]
        src["raw_text"] = "full article text from the SourceModule"
    for x in raw["observations"]:
        x["obs_id"] = o[x["obs_id"]]
        x["source_ref"] = [s[r] for r in x["source_ref"]]
    raw["market_view"]["basis_refs"] = [o[r] for r in raw["market_view"]["basis_refs"]]
    for x in raw["inferences"]:
        x["inf_id"] = inf[x["inf_id"]]
        x["premise_refs"] = [o[r] for r in x["premise_refs"]]
    for x in raw["decisions"]:
        x["decision_id"] = d[x["decision_id"]]
        x["inference_refs"] = [inf[r] for r in x["inference_refs"]]
        if "funding_for" in x:
            x["funding_for"] = [d[r] for r in x["funding_for"]]
    for x in raw["no_trade_decisions"]:
        x["reason_refs"] = [inf[r] for r in x["reason_refs"]]
    for x in raw["orders"]:
        x["decision_ref"] = d[x["decision_ref"]]
    # An uncited chain: source S99 <- O99 <- I99, cited by nothing.
    raw["sources"].append({**raw["sources"][0], "source_id": "S99"})
    raw["observations"].append({**raw["observations"][0], "obs_id": "O99", "source_ref": ["S99"]})
    raw["inferences"].append({**raw["inferences"][0], "inf_id": "I99", "premise_refs": ["O99"]})
    return raw


# --- Assembly ----------------------------------------------------------------------------------


def expected_from(raw: dict[str, Any]) -> dict[str, Any]:
    """The fixture as we would write it: no _NOTE, our schema version (the fixture is a 4.2 one)."""
    return {k: v for k, v in raw.items() if k != "_NOTE"} | {"schema_version": SCHEMA_VERSION}


def test_reassembling_team_042_reproduces_it(raw_042: dict[str, Any]) -> None:
    template = load_dplan(TEAM_042)
    plan = assemble_like(raw_042, template)
    assert dump_dplan(plan) == expected_from(raw_042)


def test_renumbers_prunes_and_cleans(raw_042: dict[str, Any]) -> None:
    template = load_dplan(TEAM_042)
    plan = assemble_like(messy(raw_042), template)
    assert dump_dplan(plan) == expected_from(raw_042)


def test_assembled_plan_passes_the_validator(raw_042: dict[str, Any]) -> None:
    plan = assemble_like(messy(raw_042), load_dplan(TEAM_042))
    context = load_portfolio_context(FIXTURE_CONTEXT)
    report = validate(dump_dplan(plan), filename=plan.filename, context=context)
    assert not report.blocking() or {f.rule_id for f in report.blocking()} == {"HOLDING_COUNT"}


def test_reference_to_a_missing_id_raises(raw_042: dict[str, Any]) -> None:
    raw = copy.deepcopy(raw_042)
    raw["decisions"][0]["inference_refs"] = ["I9"]
    with pytest.raises(AssemblyError, match="I9"):
        assemble_like(raw, load_dplan(TEAM_042))


def test_missing_source_raises(raw_042: dict[str, Any]) -> None:
    raw = copy.deepcopy(raw_042)
    raw["observations"][0]["source_ref"] = ["S42"]
    with pytest.raises(AssemblyError, match="S42"):
        assemble_like(raw, load_dplan(TEAM_042))


def test_duplicate_ids_raise(raw_042: dict[str, Any]) -> None:
    raw = copy.deepcopy(raw_042)
    raw["observations"][1]["obs_id"] = "O1"
    with pytest.raises(AssemblyError, match="duplicate"):
        assemble_like(raw, load_dplan(TEAM_042))


def test_clean_source_keeps_only_schema_fields() -> None:
    source = {
        "source_id": "S1",
        "authority": "media",
        "url": "https://example.com/a",
        "content_as_of": "2026-10-27T03:41:00+08:00",
        "raw_text": "...",
        "html": "<p>...</p>",
    }
    assert clean_source(source) == {
        "source_id": "S1",
        "authority": "media",
        "url": "https://example.com/a",
        "content_as_of": "2026-10-27T03:41:00+08:00",
    }


# --- Metadata ----------------------------------------------------------------------------------

CALLS = [
    LLMCall(provider="google", model_version="gemini-x", input_tokens=100, output_tokens=10),
    LLMCall(provider="google", model_version="gemini-x", input_tokens=200, output_tokens=20),
    LLMCall(provider="google", model_version="gemini-y", input_tokens=300, output_tokens=30),
]
START = datetime(2026, 10, 27, 5, 30, 0, 123456, tzinfo=TAIPEI)
END = datetime(2026, 10, 27, 5, 41, 7, tzinfo=TAIPEI)


def test_metadata_sums_tokens_and_formats_timestamps() -> None:
    meta = build_metadata(CALLS, run_started_at=START, run_completed_at=END, code_version="git:1")
    assert (meta.input_tokens, meta.output_tokens) == (600, 60)
    assert meta.model_provider == "google"
    assert meta.model_version == "gemini-x+gemini-y"
    assert meta.run_started_at == "2026-10-27T05:30:00+08:00"
    assert meta.run_completed_at == "2026-10-27T05:41:07+08:00"


def test_metadata_rejects_mixed_providers() -> None:
    mixed = [*CALLS, CALLS[0].model_copy(update={"provider": "anthropic"})]
    with pytest.raises(AssemblyError, match="one provider"):
        build_metadata(mixed, run_started_at=START, run_completed_at=END, code_version="git:1")


def test_metadata_needs_at_least_one_call() -> None:
    with pytest.raises(AssemblyError):
        build_metadata([], run_started_at=START, run_completed_at=END, code_version="git:1")


def test_git_code_version_format() -> None:
    assert re.fullmatch(r"git:[0-9a-f]{4,40}(-dirty)?", git_code_version())
