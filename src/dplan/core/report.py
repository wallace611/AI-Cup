"""Findings produced by validation rules, and the report that collects them."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class Severity(StrEnum):
    """Severity as the organizer's server would apply it.

    Our own pipeline treats both REJECT and WARN as blocking; INFO never blocks.
    """

    REJECT = "REJECT"
    WARN = "WARN"
    INFO = "INFO"


class Finding(BaseModel):
    model_config = ConfigDict(frozen=True)

    rule_id: str
    severity: Severity
    message: str
    location: str | None = None  # JSONPath into the D-Plan, e.g. "$.decisions[2].inference_refs"

    def __str__(self) -> str:
        where = f" at {self.location}" if self.location else ""
        return f"[{self.severity}] {self.rule_id}{where}: {self.message}"


class ValidationReport(BaseModel):
    findings: list[Finding] = []

    @property
    def ok(self) -> bool:
        """True when the server would accept the plan (no REJECT findings)."""
        return not any(f.severity is Severity.REJECT for f in self.findings)

    @property
    def clean(self) -> bool:
        """True when our pipeline may submit the plan (no REJECT or WARN findings)."""
        return all(f.severity is Severity.INFO for f in self.findings)

    def by_rule(self, rule_id: str) -> list[Finding]:
        return [f for f in self.findings if f.rule_id == rule_id]

    def blocking(self) -> list[Finding]:
        return [f for f in self.findings if f.severity is not Severity.INFO]

    def summary(self) -> str:
        if not self.findings:
            return "OK: no findings"
        status = "CLEAN" if self.clean else ("WARN" if self.ok else "REJECT")
        lines = [f"{status}: {len(self.findings)} finding(s)"]
        lines += [f"  {f}" for f in self.findings]
        return "\n".join(lines)
