import json
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
TEAM_042 = FIXTURES / "D-Plan_TEAM_042_2026-10-27.json"
TEAM_043 = FIXTURES / "D-Plan_TEAM_043_2026-10-27.json"


def read_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture
def raw_042() -> dict[str, Any]:
    return read_json(TEAM_042)


@pytest.fixture
def raw_043() -> dict[str, Any]:
    return read_json(TEAM_043)
