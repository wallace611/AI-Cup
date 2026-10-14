"""Stage 1: validation against the official JSON Schema."""

import json
from functools import cache
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from dplan.paths import DPLAN_SCHEMA_PATH
from dplan.validator.report import Finding, Severity

RULE_ID = "SCHEMA"


@cache
def _schema_validator() -> Draft202012Validator:
    with DPLAN_SCHEMA_PATH.open(encoding="utf-8") as f:
        return Draft202012Validator(json.load(f), format_checker=FormatChecker())


def check_schema(raw: dict[str, Any]) -> list[Finding]:
    errors = sorted(_schema_validator().iter_errors(raw), key=lambda e: list(e.absolute_path))
    return [
        Finding(rule_id=RULE_ID, severity=Severity.REJECT, message=e.message, location=e.json_path)
        for e in errors
    ]
