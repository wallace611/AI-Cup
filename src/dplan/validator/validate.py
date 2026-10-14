"""Validator entry points: run every stage and collect findings into one report."""

import json
from collections.abc import Collection
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from dplan.models import DPlan
from dplan.validator.doc_rules import DOC_RULES, check_filename
from dplan.validator.report import Finding, Severity, ValidationReport
from dplan.validator.schema_check import check_schema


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
    skip: Collection[str] = (),
) -> ValidationReport:
    """Validate a D-Plan given as a parsed JSON dict.

    Stages: JSON Schema, then model parsing, then document rules. If the plan cannot be parsed
    into a DPlan, later stages are skipped. `skip` lists rule ids to leave out.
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

    for rule_id, rule in DOC_RULES.items():
        if rule_id not in skip:
            findings += rule(plan)
    if filename is not None and "FILENAME" not in skip:
        findings += check_filename(plan, filename)
    return ValidationReport(findings=findings)


def validate_file(path: Path, *, skip: Collection[str] = ()) -> ValidationReport:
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
    return validate(raw, filename=path.name, skip=skip)
