"""The D-Plan models must accept exactly what the official JSON Schema accepts, and a
load/dump round trip must reproduce the input."""

import copy
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from pydantic import ValidationError

from conftest import TEAM_042, TEAM_043, read_json
from dplan.models import (
    DPlan,
    Inference,
    PortfolioContext,
    dump_dplan,
    load_dplan,
    load_universe,
    write_dplan,
)
from dplan.paths import DPLAN_SCHEMA_PATH

SCHEMA_VALIDATOR = Draft202012Validator(
    read_json(DPLAN_SCHEMA_PATH), format_checker=FormatChecker()
)


def schema_accepts(raw: dict[str, Any]) -> bool:
    return SCHEMA_VALIDATOR.is_valid(raw)


def model_accepts(raw: dict[str, Any]) -> bool:
    try:
        DPlan.model_validate(raw)
    except ValidationError:
        return False
    return True


# --- Round trip --------------------------------------------------------------------------------


@pytest.mark.parametrize("path", [TEAM_042, TEAM_043], ids=["TEAM_042", "TEAM_043"])
def test_fixture_round_trip(path: Path) -> None:
    raw = read_json(path)
    assert dump_dplan(DPlan.model_validate(raw)) == raw


@pytest.mark.parametrize("path", [TEAM_042, TEAM_043], ids=["TEAM_042", "TEAM_043"])
def test_fixtures_are_structurally_valid(path: Path) -> None:
    # TEAM_043 is a negative example, but all of its defects are semantic, not structural.
    assert schema_accepts(read_json(path))


def test_write_then_load_round_trip(tmp_path: Path) -> None:
    plan = load_dplan(TEAM_042)
    out = tmp_path / plan.filename
    write_dplan(plan, out)
    assert load_dplan(out) == plan
    assert out.name == "D-Plan_TEAM_042_2026-10-27.json"


def test_dump_keeps_required_null_and_drops_unset_optional() -> None:
    inference = Inference(
        inf_id="I1",
        premise_refs=["O1"],
        logic="x" * 20,
        counter_evidence=None,
    )
    dumped = inference.model_dump(mode="json")
    assert dumped == {
        "inf_id": "I1",
        "premise_refs": ["O1"],
        "logic": "x" * 20,
        "counter_evidence": None,
    }


def test_dump_preserves_integer_values(raw_042: dict[str, Any]) -> None:
    dumped = dump_dplan(DPlan.model_validate(raw_042))
    value = dumped["observations"][4]["values"]["dec_cut_prob_pct"]
    assert value == 71 and isinstance(value, int)


# --- Parity with the JSON Schema ---------------------------------------------------------------

Mutation = Callable[[dict[str, Any]], None]


def _set(path: str, value: Any) -> Mutation:
    def apply(raw: dict[str, Any]) -> None:
        *parents, last = path.split(".")
        node: Any = raw
        for key in parents:
            node = node[int(key)] if key.isdigit() else node[key]
        if last.isdigit():
            node[int(last)] = value
        else:
            node[last] = value

    return apply


def _delete(path: str) -> Mutation:
    def apply(raw: dict[str, Any]) -> None:
        *parents, last = path.split(".")
        node: Any = raw
        for key in parents:
            node = node[int(key)] if key.isdigit() else node[key]
        del node[last]

    return apply


REJECTED_MUTATIONS: dict[str, Mutation] = {
    "extra_top_level_field": _set("cash_ratio", 0.05),
    "extra_nested_field": _set("observations.0.raw", "raw text"),
    "wrong_schema_version": _set("schema_version", "5.0"),  # the schema accepts 4.x only
    "bad_team_id": _set("team_id", "TEAM 042"),
    "bad_trade_date": _set("trade_date", "2026/10/27"),
    "no_sources": _set("sources", []),
    "timestamp_without_tz": _set("agent_metadata.run_started_at", "2026-10-27T05:02:10"),
    "timestamp_utc": _set("agent_metadata.run_started_at", "2026-10-26T21:02:10Z"),
    "bad_source_ref": _set("observations.0.source_ref", ["SRC1"]),
    "empty_values": _set("observations.0.values", {}),
    "string_value": _set("observations.0.values.TAIEX", "23412.5"),
    "bool_value": _set("observations.0.values.TAIEX", True),
    "bad_topic": _set("observations.0.topic", "TW-market"),
    "short_statement": _set("observations.0.statement", "abc"),
    "missing_market_counter_evidence": _delete("market_view.counter_evidence"),
    "missing_inference_counter_evidence": _delete("inferences.0.counter_evidence"),
    "bad_regime": _set("market_view.regime", "bullish"),
    "cash_range_three_items": _set("market_view.posture.target_cash_pct_range", [0.1, 0.2, 0.3]),
    "cash_pct_over_limit": _set("market_view.posture.target_cash_pct_range", [0.03, 0.3]),
    "short_logic": _set("inferences.0.logic", "too short"),
    "confidence_over_one": _set("inferences.0.confidence", 1.2),
    "bad_ticker": _set("decisions.0.ticker", "233"),
    "bad_action": _set("decisions.0.action", "SELL"),
    "weight_over_cap": _set("decisions.0.target_weight", 0.3),
    "empty_inference_refs": _set("decisions.0.inference_refs", []),
    "duplicate_funding_for": _set("decisions.0.funding_for", ["D2", "D2"]),
    "odd_lot_shares": _set("orders.0.shares", 1500),
    "zero_shares": _set("orders.0.shares", 0),
    "string_shares": _set("orders.0.shares", "2000"),
    "bad_side": _set("orders.0.side", "SHORT"),
    "unknown_provider": _set("agent_metadata.model_provider", "gemini"),
    "bad_code_version": _set("agent_metadata.code_version", "git a1b2c3d"),
    "negative_tokens": _set("agent_metadata.input_tokens", -1),
}

ACCEPTED_MUTATIONS: dict[str, Mutation] = {
    "no_note": _delete("_NOTE"),
    "no_decisions": _set("decisions", []),
    "fractional_seconds": _set("agent_metadata.run_started_at", "2026-10-27T05:02:10.5+08:00"),
    "null_market_counter_evidence": _set("market_view.counter_evidence", None),
    "zero_target_weight": _set("decisions.0.target_weight", 0),
    # Leading zeros pass the schema; the Validator's ID rules reject them, not the model.
    "leading_zero_id": _set("observations.0.obs_id", "O01"),
    # Limits raised in schema v4.3.
    "schema_version_4_3": _set("schema_version", "4.3"),
    "eight_inference_refs": _set("decisions.0.inference_refs", ["I1"] * 8),
    "ten_source_refs": _set("observations.0.source_ref", ["S1"] * 10),
}

# Sources come from a separate system and pass through the model untouched. Defects inside
# them are caught only by the JSON Schema stage of the Validator.
SCHEMA_ONLY: dict[str, Mutation] = {
    "source_extra_field": _set("sources.0.content", "raw text"),
    "source_unknown_authority": _set("sources.0.authority", "platform"),
    "source_timestamp_without_tz": _set("sources.0.content_as_of", "2026-10-26T18:30:00"),
    "source_bad_id": _set("sources.0.source_id", "SRC1"),
    "source_bad_url": _set("sources.0.url", "not a url"),
    "source_missing_url": _delete("sources.0.url"),
}


@pytest.mark.parametrize("mutate", REJECTED_MUTATIONS.values(), ids=REJECTED_MUTATIONS.keys())
def test_schema_and_model_both_reject(raw_042: dict[str, Any], mutate: Mutation) -> None:
    raw = copy.deepcopy(raw_042)
    mutate(raw)
    assert not schema_accepts(raw), "mutation should be invalid under the official schema"
    assert not model_accepts(raw)


@pytest.mark.parametrize("mutate", ACCEPTED_MUTATIONS.values(), ids=ACCEPTED_MUTATIONS.keys())
def test_schema_and_model_both_accept(raw_042: dict[str, Any], mutate: Mutation) -> None:
    raw = copy.deepcopy(raw_042)
    mutate(raw)
    assert schema_accepts(raw), "mutation should be valid under the official schema"
    assert model_accepts(raw)


@pytest.mark.parametrize("mutate", SCHEMA_ONLY.values(), ids=SCHEMA_ONLY.keys())
def test_sources_are_passed_through(raw_042: dict[str, Any], mutate: Mutation) -> None:
    raw = copy.deepcopy(raw_042)
    mutate(raw)
    assert not schema_accepts(raw)
    plan = DPlan.model_validate(raw)
    assert dump_dplan(plan)["sources"] == raw["sources"]


def test_source_ids(raw_042: dict[str, Any]) -> None:
    assert DPlan.model_validate(raw_042).source_ids == ["S1", "S2", "S3", "S4", "S5"]


STRICTER_THAN_SCHEMA: dict[str, Mutation] = {
    # The schema only checks the pattern; the model also rejects dates that do not exist.
    "impossible_date": _set("trade_date", "2026-13-40"),
    # JSON Schema treats 2000.0 as an integer. We only ever emit true ints, so reject it.
    "float_shares": _set("orders.0.shares", 2000.0),
}


@pytest.mark.parametrize("mutate", STRICTER_THAN_SCHEMA.values(), ids=STRICTER_THAN_SCHEMA.keys())
def test_model_is_intentionally_stricter(raw_042: dict[str, Any], mutate: Mutation) -> None:
    raw = copy.deepcopy(raw_042)
    mutate(raw)
    assert schema_accepts(raw)
    assert not model_accepts(raw)


# --- Universe and portfolio context ------------------------------------------------------------


def test_universe_loads_150_stocks() -> None:
    universe = load_universe()
    markets = [s.market for s in universe.stocks]
    assert len(universe.tickers) == 150
    assert markets.count("twse") == 100
    assert markets.count("tpex") == 50
    assert universe.get("2330").name == "台積電"
    with pytest.raises(KeyError):
        universe.get("9999")


def test_portfolio_context_rejects_non_positive_values() -> None:
    base = {"trade_date": date(2026, 10, 27), "prev_nav": 1_000_000_000, "cash": 0}
    PortfolioContext(**base, holdings={"2330": 1000}, prev_close={"2330": 1480.0})
    with pytest.raises(ValidationError):
        PortfolioContext(**base, holdings={"2330": 0})
    with pytest.raises(ValidationError):
        PortfolioContext(**base, prev_close={"2330": 0.0})
    with pytest.raises(ValidationError):
        PortfolioContext(**{**base, "prev_nav": 0})
