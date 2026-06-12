# Copilot Instructions — Phase 4: Dependency Graph & Impact Reporting

## Context

`analyze` now produces direct (pairwise) impact warnings by matching local contract changes against the `consumes` declarations published in linked repos' lock files. Risk is a naive severity mapping isolated in `linker/risk.py`.

This phase adds the ecosystem view: a dependency graph across all linked repos, **transitive** impact propagation (A → B → C), a real risk-scoring model, and richer reports including Mermaid diagrams.

Read `linker/matcher.py`, `linker/risk.py`, and the lock-file `consumes` schema before coding. Add `networkx` to dependencies.

## Tasks

### 1. Graph builder (`impact_agent/graph/builder.py`)

```python
def build_graph(local: LockData, linked: list[tuple[LinkedRepo, LockData]]) -> nx.MultiDiGraph
```

- **Nodes**, two types (node attr `ntype`): `repo` nodes and `contract` nodes (id = contract id, attrs: kind, owning repo, file).
- **Edges**:
  - `provides`: repo → contract (owner relationship, from each lock's `contracts`).
  - `consumes`: repo → contract (from each lock's `consumes`, resolving globs against the provider's actual contract list — expand `dto:X.*` to concrete ids; unresolvable patterns become a dangling pseudo-node flagged `unresolved=True`).
- Build from lock data only; pure function, fully unit-testable.
- Derived repo-level view: `repo_dependency_graph(g)` collapses to repo → repo edges labeled with the contract ids carried.

### 2. Transitive impact (`impact_agent/graph/propagate.py`)

```python
def propagate(g, changed_contract_ids: list[str]) -> list[TransitiveImpact]

class TransitiveImpact(BaseModel):
    contract_id: str
    repo: str
    depth: int                    # 1 = direct consumer, 2 = consumer-of-consumer...
    path: list[str]               # ["PaymentService", "InvoiceService", "ReportingService"]
```

Propagation rule: a repo R is impacted at depth d+1 if R consumes any contract **provided by** a repo impacted at depth d. This intentionally over-approximates (R might consume an unrelated contract of an impacted repo) — that is correct for a warning tool; record `via_contract` on each hop so the report can show *why*, and mark depth ≥ 2 entries as "potential / verify". Use BFS; guard against cycles (visited set per contract origin); cap depth at config `settings.max_depth` (default 3).

### 3. Risk scoring (`impact_agent/linker/risk.py` — replace the naive mapping)

Deterministic score 0–100, then bucket HIGH ≥ 70, MEDIUM ≥ 40, LOW < 40:

| Factor | Points |
|---|---|
| Change severity: breaking / warning / info | 50 / 25 / 5 |
| Direct consumers count: 0 / 1–2 / 3+ | 0 / 15 / 25 |
| Transitive consumers exist (depth ≥ 2) | +10 |
| Contract kind: endpoint or event / dto | +10 / +5 (wire formats break loudest) |
| Consumer pins a versioned contract package (`via: nuget:` present) | −10 (insulated until upgrade) |

Expose the factor breakdown on the result (`RiskResult(score, level, factors: dict[str, int])`) and print it in `--verbose` mode — explainability is a feature. Keep the table in one place; unit-test each factor and the bucket edges (39/40, 69/70).

### 4. `impact-agent graph` command

- `impact-agent graph` → writes `.impact-agent/reports/dependency-graph.md` containing a Mermaid `graph LR` of the repo-level view, contract counts on edges, plus a per-contract drill-down section for contracts with ≥ 2 consumers.
- `--format json` → node-link JSON (`nx.node_link_data`) to stdout or `--output`.
- `--focus <contract-id>` → subgraph of that contract's full consumer tree only.
- Mermaid conventions: repos as rectangles, the local repo emphasized (`style ... stroke-width:3px`), unresolved pseudo-nodes as dashed. Sanitize node ids (Mermaid breaks on dots/colons — map ids to `n0, n1...` with a legend or use quoted labels).

Example output shape:

```mermaid
graph LR
  PS[PaymentService]:::local --> |Invoice, PaymentCompletedEvent| IS[InvoiceService]
  IS --> |InvoiceSummary| RS[ReportingService]
  classDef local stroke-width:3px;
```

### 5. Report enrichment (`report/generator.py`)

- Impact report gains: a **Transitive impact** section (table: repo, depth, path rendered as `PaymentService → InvoiceService → ReportingService`, "potential" tag for depth ≥ 2), the risk-factor breakdown per impact (collapsible `<details>` block), and an embedded focused Mermaid diagram for each breaking change.
- Suggested validation steps become change-kind **and** contract-kind aware (e.g., event changes suggest consumer replay/contract tests; endpoint changes suggest API contract tests + client regeneration). Extend `report/suggestions.py` to key on `(ChangeKind, ContractKind)` with fallback to `ChangeKind`.

### 6. Wire into `analyze`

`analyze` builds the graph once, runs direct matching (Phase 3) + propagation, scores everything through the new risk model, and feeds the enriched report. `--no-transitive` flag to skip propagation. Exit-code policy unchanged but driven by the new risk levels (HIGH ↔ breaking gate).

## Testing

- Extend the three-repo fixture so ReportingService consumes from InvoiceService (not PaymentService) → the `BillTo` rename must now show ReportingService as **depth-2 potential** impact with the full path.
- Cycle fixture (A consumes from B, B consumes from A) → propagation terminates, both repos reported once.
- Glob expansion in graph building (consumes `dto:X.*` expands to concrete provider contracts; unresolved pattern → dashed node).
- Risk model: table-driven tests over factor combinations + bucket boundaries.
- Mermaid output: golden-file test; verify sanitized ids render (no raw `:` in node ids).

## Acceptance criteria

- `impact-agent graph` renders a correct Mermaid diagram for the fixture ecosystem.
- The rename scenario reports InvoiceService at depth 1 (HIGH) and ReportingService at depth 2 (potential), with risk factor breakdowns visible in `--verbose`.
- Cycles cannot hang or duplicate impacts.
- mypy/ruff/pytest clean.

## Out of scope

AI recommendations, CI/CD templates, notifications, packaging.
