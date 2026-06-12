"""Build the cross-repo dependency graph from lock-file data only (pure)."""

from __future__ import annotations

from fnmatch import fnmatchcase
from typing import Any

import networkx as nx

from impact_agent.config import LinkedRepo


def build_graph(
    local_name: str,
    local_lock: dict[str, Any],
    linked: list[tuple[LinkedRepo, dict[str, Any]]],
) -> nx.MultiDiGraph:
    """Nodes: repos (ntype=repo) and contracts (ntype=contract).

    Edges: `provides` repo -> contract, `consumes` repo -> contract. Consumes
    globs are expanded against the provider's actual contract list; patterns
    that resolve to nothing become dangling pseudo-nodes flagged unresolved.
    """
    g = nx.MultiDiGraph()

    repos: list[tuple[str, dict[str, Any]]] = [(local_name, local_lock)] + [
        (r.name, lock) for r, lock in linked
    ]

    g.add_node(local_name, ntype="repo", local=True)
    for repo_name, _ in repos[1:]:
        g.add_node(repo_name, ntype="repo", local=False)

    # provides edges + contract nodes
    contracts_by_repo: dict[str, list[str]] = {}
    for repo_name, lock in repos:
        contract_entries: dict[str, Any] = lock.get("contracts") or {}
        contracts_by_repo[repo_name] = sorted(contract_entries)
        for cid, entry in sorted(contract_entries.items()):
            kind = entry.get("kind", "") if isinstance(entry, dict) else ""
            file = entry.get("file", "") if isinstance(entry, dict) else ""
            g.add_node(cid, ntype="contract", kind=kind, repo=repo_name, file=file)
            g.add_edge(repo_name, cid, etype="provides")

    all_contract_ids = sorted({cid for ids in contracts_by_repo.values() for cid in ids})

    # consumes edges, expanding globs against provider contract lists
    for repo_name, lock in repos:
        for decl in lock.get("consumes") or []:
            from_repo = str(decl.get("from", "*"))
            candidates = (
                contracts_by_repo.get(from_repo, [])
                if from_repo != "*" and from_repo in contracts_by_repo
                else all_contract_ids
            )
            for pattern in decl.get("contracts", []):
                pattern = str(pattern)
                matched = [c for c in candidates if c == pattern or fnmatchcase(c, pattern)]
                if matched:
                    for cid in matched:
                        g.add_edge(repo_name, cid, etype="consumes", pattern=pattern)
                else:
                    pseudo = f"unresolved:{pattern}"
                    g.add_node(pseudo, ntype="contract", unresolved=True, repo=from_repo)
                    g.add_edge(repo_name, pseudo, etype="consumes", pattern=pattern)

    return g


def repo_dependency_graph(g: nx.MultiDiGraph) -> nx.DiGraph:
    """Collapse to provider-repo -> consumer-repo edges labeled with contract ids."""
    rg = nx.DiGraph()
    for node, data in g.nodes(data=True):
        if data.get("ntype") == "repo":
            rg.add_node(node, **data)

    for consumer, contract, edata in g.edges(data=True):
        if edata.get("etype") != "consumes":
            continue
        provider = g.nodes[contract].get("repo")
        if not provider or provider == consumer or provider not in rg:
            continue
        if rg.has_edge(provider, consumer):
            contracts: list[str] = rg.edges[provider, consumer]["contracts"]
            if contract not in contracts:
                contracts.append(contract)
                contracts.sort()
        else:
            rg.add_edge(provider, consumer, contracts=[contract])

    return rg
