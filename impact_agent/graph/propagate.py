"""Transitive impact propagation over the dependency graph (pure, cycle-safe)."""

from __future__ import annotations

import networkx as nx
from pydantic import BaseModel


class TransitiveImpact(BaseModel):
    contract_id: str  # the originally changed contract
    repo: str  # impacted repo
    depth: int  # 1 = direct consumer
    path: list[str]  # repo path, e.g. ["PaymentService", "InvoiceService", ...]
    via_contract: str  # contract carried on the last hop


def _consumers_of(g: nx.MultiDiGraph, contract_id: str) -> list[str]:
    consumers = {
        repo
        for repo, _, edata in g.in_edges(contract_id, data=True)
        if edata.get("etype") == "consumes"
    }
    return sorted(consumers)


def _provided_by(g: nx.MultiDiGraph, repo: str) -> list[str]:
    return sorted(
        {
            contract
            for _, contract, edata in g.out_edges(repo, data=True)
            if edata.get("etype") == "provides"
        }
    )


def propagate(
    g: nx.MultiDiGraph, changed_contract_ids: list[str], max_depth: int = 3
) -> list[TransitiveImpact]:
    """BFS over consumes edges: a repo is impacted at depth d+1 if it consumes any
    contract provided by a repo impacted at depth d. Over-approximates by design.
    """
    results: list[TransitiveImpact] = []

    for origin in changed_contract_ids:
        if origin not in g:
            continue
        owner = g.nodes[origin].get("repo")
        if not owner:
            continue

        visited: set[str] = {owner}
        # (repo, depth, path); at depth 0 only the origin contract radiates
        queue: list[tuple[str, int, list[str]]] = [(owner, 0, [owner])]

        while queue:
            repo, depth, path = queue.pop(0)
            if depth >= max_depth:
                continue

            radiating = [origin] if depth == 0 else _provided_by(g, repo)
            for contract in radiating:
                for consumer in _consumers_of(g, contract):
                    if consumer in visited:
                        continue
                    visited.add(consumer)
                    new_path = path + [consumer]
                    results.append(
                        TransitiveImpact(
                            contract_id=origin,
                            repo=consumer,
                            depth=depth + 1,
                            path=new_path,
                            via_contract=contract,
                        )
                    )
                    queue.append((consumer, depth + 1, new_path))

    return sorted(results, key=lambda t: (t.contract_id, t.depth, t.repo))
