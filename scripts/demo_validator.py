"""How to run the Validator in code on a D-Plan file.

    python scripts/demo_validator.py

The same from the command line:
    python -m dplan.validator tests/fixtures/*.json --context tests/fixtures/context_2026-10-27.json
"""

from dplan.models import load_portfolio_context
from dplan.paths import REPO_ROOT
from dplan.validator import validate_file

fixtures = REPO_ROOT / "tests" / "fixtures"

# 1. The portfolio after T-1, needed for the portfolio rules (cash, weights, posture...).
context = load_portfolio_context(fixtures / "context_2026-10-27.json")

# 2. Validate a good file. The fixtures are excerpts with 3 holdings, so skip HOLDING_COUNT.
report = validate_file(
    fixtures / "D-Plan_TEAM_042_2026-10-27.json", context=context, skip={"HOLDING_COUNT"}
)
print("TEAM_042 clean:", report.clean)

# 3. Validate a bad file and read the findings.
report = validate_file(
    fixtures / "D-Plan_TEAM_043_2026-10-27.json", context=context, skip={"HOLDING_COUNT"}
)
print("TEAM_043 clean:", report.clean, "| accepted by the organizer:", report.ok)
for finding in report.findings:
    print(f"  [{finding.severity.value}] {finding.rule_id}: {finding.message}")
