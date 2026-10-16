"""Document-level Validator rules: fixtures plus one passing and one failing case per rule."""

import copy
from pathlib import Path
from typing import Any

import pytest

from conftest import TEAM_042, TEAM_043
from dplan.validator import Severity, validate, validate_file


def mutated(raw: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """Deep-copy `raw` and apply changes given as dotted paths, e.g. decisions__0__ticker."""
    out = copy.deepcopy(raw)
    for dotted, value in changes.items():
        *parents, last = dotted.split("__")
        node: Any = out
        for key in parents:
            node = node[int(key)] if key.isdigit() else node[key]
        node[int(last) if last.isdigit() else last] = value
    return out


def rule_ids(report) -> set[str]:  # type: ignore[no-untyped-def]
    return {f.rule_id for f in report.blocking()}


# --- Fixtures ----------------------------------------------------------------------------------


def test_team_042_is_clean() -> None:
    report = validate_file(TEAM_042)
    assert report.clean, report.summary()
    assert report.findings == []


def test_team_043_rejects_orphan_i9_only() -> None:
    report = validate_file(TEAM_043)
    assert not report.ok
    blocking = report.blocking()
    assert len(blocking) == 1, report.summary()
    finding = blocking[0]
    assert finding.rule_id == "REF_ORPHAN"
    assert finding.severity is Severity.REJECT
    assert finding.location == "$.decisions[2].inference_refs"
    assert "D3" in finding.message and "I9" in finding.message


# --- SCHEMA / MODEL / JSON ---------------------------------------------------------------------


def test_schema_failure_stops_before_doc_rules(raw_042: dict[str, Any]) -> None:
    raw = mutated(raw_042, orders__0__shares=1500, decisions__0__inference_refs=["I9"])
    report = validate(raw)
    assert rule_ids(report) == {"SCHEMA"}
    assert report.findings[0].location == "$.orders[0].shares"


def test_model_only_failure_is_reported(raw_042: dict[str, Any]) -> None:
    report = validate(mutated(raw_042, trade_date="2026-13-40"))
    assert rule_ids(report) == {"MODEL"}


def test_source_defect_is_schema_reject_but_doc_rules_still_run(raw_042: dict[str, Any]) -> None:
    raw = mutated(raw_042, sources__0__authority="platform", decisions__0__inference_refs=["I9"])
    assert rule_ids(validate(raw)) == {"SCHEMA", "REF_ORPHAN"}


def test_unreadable_file(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    assert rule_ids(validate_file(path)) == {"JSON"}


# --- ID_FORMAT ---------------------------------------------------------------------------------


def test_id_leading_zero(raw_042: dict[str, Any]) -> None:
    raw = mutated(raw_042, inferences__0__inf_id="I01", decisions__0__inference_refs=["I01"])
    report = validate(raw)
    assert rule_ids(report) == {"ID_FORMAT"}
    assert "leading zeros" in report.findings[0].message


def test_id_gap(raw_042: dict[str, Any]) -> None:
    raw = mutated(
        raw_042,
        inferences__2__inf_id="I4",
        no_trade_decisions__0__reason_refs=["I4"],
        no_trade_decisions__1__reason_refs=["I4"],
    )
    assert rule_ids(validate(raw)) == {"ID_FORMAT"}


def test_id_duplicate(raw_042: dict[str, Any]) -> None:
    report = validate(mutated(raw_042, observations__1__obs_id="O1"))
    assert "ID_FORMAT" in rule_ids(report)
    assert "duplicates ['O1']" in report.by_rule("ID_FORMAT")[0].message


def test_id_out_of_order(raw_042: dict[str, Any]) -> None:
    raw = copy.deepcopy(raw_042)
    raw["sources"].reverse()
    assert rule_ids(validate(raw)) == {"ID_FORMAT"}


# --- REF_ORPHAN / REF_UNUSED -------------------------------------------------------------------

ORPHANS = {
    "source_ref": {"observations__0__source_ref": ["S9"]},
    "basis_refs": {"market_view__basis_refs": ["O9"]},
    "premise_refs": {"inferences__0__premise_refs": ["O9"]},
    "inference_refs": {"decisions__0__inference_refs": ["I9"]},
    "reason_refs": {"no_trade_decisions__0__reason_refs": ["I9"]},
    "decision_ref": {"orders__0__decision_ref": "D9"},
    "funding_for": {"decisions__0__funding_for": ["D9"]},
}


@pytest.mark.parametrize("changes", ORPHANS.values(), ids=ORPHANS.keys())
def test_ref_orphan(raw_042: dict[str, Any], changes: dict[str, Any]) -> None:
    report = validate(mutated(raw_042, **changes))
    assert "REF_ORPHAN" in rule_ids(report)
    assert not report.ok


def test_ref_unused_is_info_only(raw_042: dict[str, Any]) -> None:
    raw = copy.deepcopy(raw_042)
    raw["sources"].append({**raw["sources"][0], "source_id": "S6"})
    report = validate(raw)
    assert report.clean
    assert [f.message for f in report.by_rule("REF_UNUSED")] == [
        "S6 is not referenced by any lower layer"
    ]


# --- ORDER_DECISION ----------------------------------------------------------------------------


def test_order_ticker_mismatch(raw_042: dict[str, Any]) -> None:
    assert rule_ids(validate(mutated(raw_042, orders__0__ticker="2317"))) == {"ORDER_DECISION"}


def test_order_side_contradicts_action(raw_042: dict[str, Any]) -> None:
    assert rule_ids(validate(mutated(raw_042, orders__0__side="BUY"))) == {"ORDER_DECISION"}


def test_two_orders_for_one_decision(raw_042: dict[str, Any]) -> None:
    raw = copy.deepcopy(raw_042)
    raw["orders"].append(copy.deepcopy(raw["orders"][0]))
    report = validate(raw)
    assert rule_ids(report) == {"ORDER_DECISION"}
    assert "D1 has 2 orders" in report.findings[0].message


# --- TICKER_DUP --------------------------------------------------------------------------------


def test_ticker_in_both_decisions_and_no_trade(raw_042: dict[str, Any]) -> None:
    assert rule_ids(validate(mutated(raw_042, no_trade_decisions__0__ticker="2330"))) == {
        "TICKER_DUP"
    }


def test_ticker_twice_in_no_trade(raw_042: dict[str, Any]) -> None:
    assert rule_ids(validate(mutated(raw_042, no_trade_decisions__1__ticker="2317"))) == {
        "TICKER_DUP"
    }


# --- ACTION_WEIGHT -----------------------------------------------------------------------------


def test_sell_all_with_positive_weight(raw_042: dict[str, Any]) -> None:
    raw = mutated(raw_042, decisions__0__action="SELL_ALL")
    assert rule_ids(validate(raw)) == {"ACTION_WEIGHT"}


def test_trim_to_zero_should_be_sell_all(raw_042: dict[str, Any]) -> None:
    raw = mutated(raw_042, decisions__0__target_weight=0)
    assert rule_ids(validate(raw)) == {"ACTION_WEIGHT"}


def test_sell_all_with_zero_weight_passes(raw_042: dict[str, Any]) -> None:
    raw = mutated(raw_042, decisions__0__action="SELL_ALL", decisions__0__target_weight=0)
    assert validate(raw).clean


# --- FUNDING_TARGET ----------------------------------------------------------------------------


def test_funding_for_on_a_buy(raw_042: dict[str, Any]) -> None:
    raw = mutated(raw_042, decisions__1__funding_for=["D1"])
    report = validate(raw)
    assert rule_ids(report) == {"FUNDING_TARGET"}
    # Both defects are reported: D2 is a BUY, and its target D1 is a TRIM.
    assert len(report.by_rule("FUNDING_TARGET")) == 2


def test_funding_for_pointing_at_a_sell(raw_042: dict[str, Any]) -> None:
    raw = mutated(raw_042, decisions__0__funding_for=["D1"])
    assert rule_ids(validate(raw)) == {"FUNDING_TARGET"}


# --- CASH_RANGE_ORDER --------------------------------------------------------------------------


def test_cash_range_reversed(raw_042: dict[str, Any]) -> None:
    raw = mutated(raw_042, market_view__posture__target_cash_pct_range=[0.10, 0.03])
    assert rule_ids(validate(raw)) == {"CASH_RANGE_ORDER"}


def test_cash_range_equal_bounds_passes(raw_042: dict[str, Any]) -> None:
    raw = mutated(raw_042, market_view__posture__target_cash_pct_range=[0.05, 0.05])
    assert validate(raw).clean


# --- TIME_LOOKAHEAD ----------------------------------------------------------------------------


def test_source_fetched_after_run_completed(raw_042: dict[str, Any]) -> None:
    raw = mutated(raw_042, sources__4__fetched_at="2026-10-28T08:00:00+08:00")
    report = validate(raw)
    assert rule_ids(report) == {"TIME_LOOKAHEAD"}
    assert report.findings[0].location == "$.sources[4].fetched_at"


def test_content_as_of_after_run_completed(raw_042: dict[str, Any]) -> None:
    raw = mutated(raw_042, sources__0__content_as_of="2026-10-28T07:52:37+08:00")
    assert rule_ids(validate(raw)) == {"TIME_LOOKAHEAD"}


def test_content_as_of_equal_to_run_completed_passes(raw_042: dict[str, Any]) -> None:
    raw = mutated(raw_042, sources__0__content_as_of="2026-10-28T07:52:36+08:00")
    assert validate(raw).clean


def test_run_started_after_completed(raw_042: dict[str, Any]) -> None:
    raw = mutated(raw_042, agent_metadata__run_started_at="2026-10-28T08:00:00+08:00")
    assert rule_ids(validate(raw)) == {"TIME_LOOKAHEAD"}


def test_malformed_source_time_does_not_crash(raw_042: dict[str, Any]) -> None:
    raw = mutated(raw_042, sources__0__content_as_of="2026-10-28T09:00:00")
    assert rule_ids(validate(raw)) == {"SCHEMA"}


# --- FILENAME / skip ---------------------------------------------------------------------------


def test_filename_mismatch(raw_042: dict[str, Any]) -> None:
    report = validate(raw_042, filename="D-Plan_TEAM_042_2026-10-29.json")
    assert rule_ids(report) == {"FILENAME"}


def test_filename_match(raw_042: dict[str, Any]) -> None:
    assert validate(raw_042, filename="D-Plan_TEAM_042_2026-10-28.json").clean


def test_skip_rules() -> None:
    assert validate_file(TEAM_043, skip={"REF_ORPHAN"}).clean


# --- CLI ---------------------------------------------------------------------------------------


def test_cli_expands_wildcards() -> None:
    from dplan.validator.__main__ import expand

    pattern = str(TEAM_042.parent / "D-Plan_TEAM_04*.json")
    assert expand([pattern]) == [TEAM_042, TEAM_043]


def test_cli_keeps_unmatched_pattern() -> None:
    from dplan.validator.__main__ import expand

    assert expand(["nothing_here_*.json"]) == [Path("nothing_here_*.json")]


def test_model_finding_location_uses_jsonpath_style(raw_042: dict[str, Any]) -> None:
    report = validate(mutated(raw_042, orders__0__shares=2000.0))
    assert [f.location for f in report.findings] == ["$.orders[0].shares"]
