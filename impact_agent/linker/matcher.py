"""Pure impact matcher: local contract changes x linked repos' consumes declarations."""

from __future__ import annotations

from fnmatch import fnmatchcase
from typing import Any

from pydantic import BaseModel

from impact_agent.config import LinkedRepo
from impact_agent.diff.engine import Change, ChangeKind
from impact_agent.linker.risk import RiskLevel, naive_risk


class Impact(BaseModel):
    change: Change
    repo: str  # consumer repo name
    consumed_id: str  # contract id that matched
    matched_by: str  # which consumes pattern matched
    consumer_files: list[str] = []
    risk: RiskLevel
    via: str | None = None  # consumes decl's package hint, if any
    risk_factors: dict[str, int] | None = None  # filled by the Phase 4 scorer


def _change_contract_ids(change: Change) -> list[str]:
    """Contract ids a change touches (rename changes also match their new id)."""
    ids = [change.contract_id]
    if (
        change.kind == ChangeKind.PROBABLE_RENAME
        and change.new
        and ":" in change.new
        and change.new != change.contract_id
    ):
        ids.append(change.new)
    return ids


def match_impacts(
    changes: list[Change],
    consumers: list[tuple[LinkedRepo, dict[str, Any]]],
    local_project: str,
) -> list[Impact]:
    """Match local changes against each consumer's published `consumes` block.

    `consumers` pairs each linked repo with its parsed contracts.lock.json.
    Pure function: no I/O.
    """
    impacts: list[Impact] = []

    for repo, lock in consumers:
        decls = lock.get("consumes") or []
        contracts_in_lock: dict[str, Any] = lock.get("contracts") or {}

        for decl in decls:
            from_repo = str(decl.get("from", "*"))
            if not fnmatchcase(local_project, from_repo):
                continue
            patterns = [str(p) for p in decl.get("contracts", [])]
            via = decl.get("via")

            for change in changes:
                for contract_id in _change_contract_ids(change):
                    matched_pattern = next(
                        (p for p in patterns if p == contract_id or fnmatchcase(contract_id, p)),
                        None,
                    )
                    if matched_pattern is None:
                        continue

                    consumer_files: list[str] = []
                    consumer_entry = contracts_in_lock.get(contract_id)
                    if isinstance(consumer_entry, dict) and consumer_entry.get("file"):
                        consumer_files = [str(consumer_entry["file"])]

                    impacts.append(
                        Impact(
                            change=change,
                            repo=repo.name,
                            consumed_id=contract_id,
                            matched_by=matched_pattern,
                            consumer_files=consumer_files,
                            risk=naive_risk(change.severity),
                            via=via if isinstance(via, str) else None,
                        )
                    )
                    break  # one impact per (change, decl)

    return sorted(impacts, key=lambda i: (i.change.contract_id, i.repo, i.consumed_id))
