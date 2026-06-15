"""Mermaid rendering of the dependency graph (ids sanitized: n0, n1, ...)."""

from __future__ import annotations

import networkx as nx


def _short(contract_id: str) -> str:
    """Human-friendly contract label: last dotted segment of the id."""
    tail = contract_id.split(":")[-1]
    return tail.split(".")[-1] if "." in tail else tail


def mermaid_repo_graph(rg: nx.DiGraph, local_name: str | None = None) -> str:
    """Render the repo-level dependency graph as a Mermaid `graph LR` block.

    Repo ids are mapped to n0, n1, ... because Mermaid breaks on dots/colons.
    The local repo is emphasized; unresolved pseudo-nodes render dashed.
    """
    ids: dict[str, str] = {}
    lines: list[str] = ["graph LR"]

    for i, node in enumerate(sorted(rg.nodes)):
        ids[node] = f"n{i}"

    for node in sorted(rg.nodes):
        nid = ids[node]
        label = node.replace('"', "'")
        if rg.nodes[node].get("unresolved"):
            lines.append(f'  {nid}["{label}"]:::unresolved')
        elif local_name is not None and node == local_name:
            lines.append(f'  {nid}["{label}"]:::local')
        else:
            lines.append(f'  {nid}["{label}"]')

    for src, dst, data in sorted(rg.edges(data=True)):
        contracts = data.get("contracts") or []
        if contracts:
            label = ", ".join(_short(c) for c in contracts)
            lines.append(f'  {ids[src]} -->|"{label}"| {ids[dst]}')
        else:
            lines.append(f"  {ids[src]} --> {ids[dst]}")

    lines.append("  classDef local stroke-width:3px;")
    lines.append("  classDef unresolved stroke-dasharray:5 5;")
    return "\n".join(lines) + "\n"


def focused_subgraph(g: nx.MultiDiGraph, contract_id: str) -> nx.DiGraph:
    """Repo-level subgraph of one contract's full consumer tree."""
    sub = nx.DiGraph()
    if contract_id not in g:
        return sub

    owner = g.nodes[contract_id].get("repo")
    if owner:
        sub.add_node(owner, local=True)

    # BFS outward over consumes edges
    frontier = [(contract_id, owner)]
    seen_contracts = {contract_id}
    while frontier:
        cid, provider = frontier.pop(0)
        consumers = {
            r for r, _, ed in g.in_edges(cid, data=True) if ed.get("etype") == "consumes"
        }
        for consumer in sorted(consumers):
            if provider:
                if sub.has_edge(provider, consumer):
                    edge_contracts: list[str] = sub.edges[provider, consumer]["contracts"]
                    if cid not in edge_contracts:
                        edge_contracts.append(cid)
                        edge_contracts.sort()
                else:
                    sub.add_edge(provider, consumer, contracts=[cid])
            # everything this consumer provides may carry the impact onward
            for _, provided, ed in g.out_edges(consumer, data=True):
                if ed.get("etype") == "provides" and provided not in seen_contracts:
                    seen_contracts.add(provided)
                    frontier.append((provided, consumer))

    return sub
