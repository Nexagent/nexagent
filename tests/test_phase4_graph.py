"""Phase 4: graph builder, transitive propagation, risk scoring, Mermaid export."""

from __future__ import annotations

from typing import Any

import pytest

from impact_agent.config import LinkedRepo
from impact_agent.diff.engine import Change, ChangeKind, Severity
from impact_agent.graph.builder import build_graph, repo_dependency_graph
from impact_agent.graph.mermaid import focused_subgraph, mermaid_repo_graph
from impact_agent.graph.propagate import propagate
from impact_agent.linker.risk import score_risk
from impact_agent.models import ContractKind


def _lock(
    contracts: dict[str, Any] | None = None,
    consumes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {"version": "2", "contracts": contracts or {}, "consumes": consumes or []}


def _contract(cid: str, kind: str = "dto") -> dict[str, Any]:
    return {"id": cid, "kind": kind, "file": f"src/{cid.split('.')[-1]}.cs"}


INVOICE = "dto:Payments.Contracts.Invoice"
SUMMARY = "dto:Invoicing.Contracts.InvoiceSummary"


def _three_repo_graph() -> Any:
    """PaymentService provides Invoice; InvoiceService consumes it and provides
    InvoiceSummary; ReportingService consumes InvoiceSummary (depth-2 chain)."""
    payment_lock = _lock(contracts={INVOICE: _contract(INVOICE)})
    invoice_lock = _lock(
        contracts={SUMMARY: _contract(SUMMARY)},
        consumes=[{"from": "PaymentService", "contracts": [INVOICE]}],
    )
    reporting_lock = _lock(
        consumes=[{"from": "InvoiceService", "contracts": [SUMMARY]}],
    )
    return build_graph(
        "PaymentService",
        payment_lock,
        [
            (LinkedRepo(name="InvoiceService", path="../i"), invoice_lock),
            (LinkedRepo(name="ReportingService", path="../r"), reporting_lock),
        ],
    )


def test_build_graph_nodes_and_edges() -> None:
    g = _three_repo_graph()
    assert g.nodes["PaymentService"]["ntype"] == "repo"
    assert g.nodes[INVOICE]["ntype"] == "contract"
    assert g.nodes[INVOICE]["repo"] == "PaymentService"
    etypes = {(u, v, d["etype"]) for u, v, d in g.edges(data=True)}
    assert ("PaymentService", INVOICE, "provides") in etypes
    assert ("InvoiceService", INVOICE, "consumes") in etypes
    assert ("ReportingService", SUMMARY, "consumes") in etypes


def test_glob_expansion_in_consumes() -> None:
    payment_lock = _lock(contracts={INVOICE: _contract(INVOICE)})
    consumer_lock = _lock(
        consumes=[{"from": "PaymentService", "contracts": ["dto:Payments.Contracts.*"]}]
    )
    g = build_graph(
        "PaymentService",
        payment_lock,
        [(LinkedRepo(name="C", path="../c"), consumer_lock)],
    )
    # glob expanded to the concrete contract id
    assert any(
        v == INVOICE and d["etype"] == "consumes" for _, v, d in g.out_edges("C", data=True)
    )


def test_unresolved_pattern_becomes_dashed_pseudo_node() -> None:
    payment_lock = _lock(contracts={INVOICE: _contract(INVOICE)})
    consumer_lock = _lock(consumes=[{"from": "PaymentService", "contracts": ["dto:Nope.*"]}])
    g = build_graph(
        "PaymentService",
        payment_lock,
        [(LinkedRepo(name="C", path="../c"), consumer_lock)],
    )
    assert g.nodes["unresolved:dto:Nope.*"]["unresolved"] is True


def test_repo_dependency_graph_collapses_to_provider_consumer() -> None:
    g = _three_repo_graph()
    rg = repo_dependency_graph(g)
    assert rg.has_edge("PaymentService", "InvoiceService")
    assert rg.edges["PaymentService", "InvoiceService"]["contracts"] == [INVOICE]
    assert rg.has_edge("InvoiceService", "ReportingService")


def test_propagate_depth_2() -> None:
    g = _three_repo_graph()
    results = propagate(g, [INVOICE], max_depth=3)
    by_repo = {t.repo: t for t in results}
    assert by_repo["InvoiceService"].depth == 1
    assert by_repo["ReportingService"].depth == 2
    assert by_repo["ReportingService"].path == [
        "PaymentService",
        "InvoiceService",
        "ReportingService",
    ]
    assert by_repo["ReportingService"].via_contract == SUMMARY


def test_propagate_respects_max_depth() -> None:
    g = _three_repo_graph()
    results = propagate(g, [INVOICE], max_depth=1)
    assert {t.repo for t in results} == {"InvoiceService"}


def test_propagate_cycle_terminates() -> None:
    a_contract = "dto:A.Thing"
    b_contract = "dto:B.Thing"
    a_lock = _lock(
        contracts={a_contract: _contract(a_contract)},
        consumes=[{"from": "B", "contracts": [b_contract]}],
    )
    b_lock = _lock(
        contracts={b_contract: _contract(b_contract)},
        consumes=[{"from": "A", "contracts": [a_contract]}],
    )
    g = build_graph("A", a_lock, [(LinkedRepo(name="B", path="../b"), b_lock)])
    results = propagate(g, [a_contract], max_depth=5)
    # B impacted once; propagation does not loop back to A or hang
    assert [t.repo for t in results] == ["B"]


def _breaking() -> Change:
    return Change(
        kind=ChangeKind.PROBABLE_RENAME,
        severity=Severity.BREAKING,
        contract_id=INVOICE,
        detail="x",
    )


def _warning() -> Change:
    return Change(
        kind=ChangeKind.RESPONSE_TYPE_CHANGED,
        severity=Severity.WARNING,
        contract_id=INVOICE,
        detail="x",
    )


def _info() -> Change:
    return Change(
        kind=ChangeKind.CONTRACT_ADDED,
        severity=Severity.INFO,
        contract_id=INVOICE,
        detail="x",
    )


@pytest.mark.parametrize(
    ("change", "consumers", "transitive", "kind", "via", "expected_score", "expected_level"),
    [
        # breaking(50) + 1-2 consumers(15) + dto(5) = 70 -> HIGH boundary
        (_breaking(), 1, False, ContractKind.DTO, False, 70, "HIGH"),
        # breaking(50) + 3+(25) + transitive(10) + event(10) = 95 HIGH
        (_breaking(), 3, True, ContractKind.EVENT, False, 95, "HIGH"),
        # breaking(50) + 1(15) + dto(5) - pin(10) = 60 MEDIUM
        (_breaking(), 1, False, ContractKind.DTO, True, 60, "MEDIUM"),
        # warning(25) + 1(15) = 40 -> MEDIUM boundary
        (_warning(), 1, False, None, False, 40, "MEDIUM"),
        # warning(25) + 0 + dto(5) = 30 LOW
        (_warning(), 0, False, ContractKind.DTO, False, 30, "LOW"),
        # info(5) + 3+(25) + endpoint(10) = 40 MEDIUM
        (_info(), 3, False, ContractKind.ENDPOINT, False, 40, "MEDIUM"),
        # info(5) alone = 5 LOW
        (_info(), 0, False, None, False, 5, "LOW"),
        # bucket edge 69 -> MEDIUM: breaking(50)+1(15)+dto(5)-pin(10)+transitive(10) = 70 HIGH
        (_breaking(), 1, True, ContractKind.DTO, True, 70, "HIGH"),
        # bucket edge 39 -> LOW: warning(25)+1(15)-pin(10)+... = 30 LOW
        (_warning(), 1, False, None, True, 30, "LOW"),
    ],
)
def test_risk_scoring_table(
    change: Change,
    consumers: int,
    transitive: bool,
    kind: ContractKind | None,
    via: bool,
    expected_score: int,
    expected_level: str,
) -> None:
    result = score_risk(
        change,
        direct_consumers=consumers,
        has_transitive=transitive,
        contract_kind=kind,
        via_package=via,
    )
    assert result.score == expected_score
    assert result.level == expected_level
    assert sum(result.factors.values()) == expected_score


def test_mermaid_sanitized_ids() -> None:
    g = _three_repo_graph()
    rg = repo_dependency_graph(g)
    mermaid = mermaid_repo_graph(rg, "PaymentService")
    assert mermaid.startswith("graph LR")
    # node ids are n0, n1... with quoted labels; no raw colons in node ids
    for line in mermaid.splitlines():
        if "[" in line and "-->" not in line:
            node_id = line.strip().split("[")[0]
            assert ":" not in node_id
    assert ':::local' in mermaid
    assert 'classDef local' in mermaid


def test_focused_subgraph_follows_consumer_tree() -> None:
    g = _three_repo_graph()
    sub = focused_subgraph(g, INVOICE)
    assert sub.has_edge("PaymentService", "InvoiceService")
    assert sub.has_edge("InvoiceService", "ReportingService")
