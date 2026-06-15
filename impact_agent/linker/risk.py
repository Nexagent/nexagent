"""Risk assessment for cross-repo impacts.

Phase 3 used a naive severity mapping; Phase 4 replaced it with a deterministic
0-100 scoring model. Both live here so callers can choose, and the factor table
stays in one place.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from impact_agent.diff.engine import Change, Severity
from impact_agent.models import ContractKind

RiskLevel = Literal["HIGH", "MEDIUM", "LOW"]

_HIGH_THRESHOLD = 70
_MEDIUM_THRESHOLD = 40

_SEVERITY_POINTS: dict[Severity, int] = {
    Severity.BREAKING: 50,
    Severity.WARNING: 25,
    Severity.INFO: 5,
}


class RiskResult(BaseModel):
    score: int
    level: RiskLevel
    factors: dict[str, int]


def naive_risk(severity: Severity) -> RiskLevel:
    """Phase 3 mapping: breaking -> HIGH, warning -> MEDIUM, info -> LOW."""
    if severity == Severity.BREAKING:
        return "HIGH"
    if severity == Severity.WARNING:
        return "MEDIUM"
    return "LOW"


def score_risk(
    change: Change,
    *,
    direct_consumers: int,
    has_transitive: bool = False,
    contract_kind: ContractKind | None = None,
    via_package: bool = False,
) -> RiskResult:
    """Deterministic risk score with an explainable factor breakdown."""
    factors: dict[str, int] = {}

    factors["severity"] = _SEVERITY_POINTS[change.severity]

    if direct_consumers >= 3:
        factors["direct_consumers"] = 25
    elif direct_consumers >= 1:
        factors["direct_consumers"] = 15
    else:
        factors["direct_consumers"] = 0

    if has_transitive:
        factors["transitive_consumers"] = 10

    if contract_kind in (ContractKind.ENDPOINT, ContractKind.EVENT):
        factors["contract_kind"] = 10
    elif contract_kind == ContractKind.DTO:
        factors["contract_kind"] = 5

    if via_package:
        factors["versioned_package_pin"] = -10

    score = max(0, min(100, sum(factors.values())))

    level: RiskLevel
    if score >= _HIGH_THRESHOLD:
        level = "HIGH"
    elif score >= _MEDIUM_THRESHOLD:
        level = "MEDIUM"
    else:
        level = "LOW"

    return RiskResult(score=score, level=level, factors=factors)
