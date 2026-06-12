# Copilot Instructions — Phase 3: Cross-Repository Comparison & Warnings

## Context

The agent can now keep a repo's own snapshot current (`update`) and classify local contract changes (diff engine, `Change` model with severities). `config.yaml` already records `linked_repos` and an as-yet-unused `consumes: list[str]`.

This phase delivers the core product value: `impact-agent analyze` reads the **snapshot files of linked repos only** (never their source code), determines which of the local repo's pending/recent contract changes affect which consumers, and emits warnings plus a markdown impact report.

Read `config.py`, `diff/engine.py`, and `snapshot/reader.py` before coding.

## Conventions

As before. New rules:
- Network access is allowed **only** in `impact_agent/linker/` and only to fetch the two snapshot files. Everything else stays offline.
- All cross-repo logic operates on lock-file data (`contracts.lock.json`). The markdown is for humans; never parse it.

## Tasks

### 1. Consumption declarations

Extend config (consumer side — e.g., InvoiceService declares):

```yaml
consumes:
  - from: PaymentService
    contracts:
      - "dto:Payments.Contracts.Invoice"          # exact id
      - "dto:Payments.Contracts.*"                # glob on contract id allowed
    via: nuget:Payments.Contracts                  # optional, informational
```

Model: `ConsumesDecl(from_repo: str, contracts: list[str], via: str | None)` (alias `from` → `from_repo`). Update `init` to optionally prompt for these. Keep backward compat with the Phase 1 flat `consumes: list[str]` shape (treat as `from: *`).

**Publish consumption in the snapshot**: `write_snapshot` adds a top-level `"consumes"` block to the lock file (and a `## Consumed Contracts` section to the markdown) so that *provider* repos can discover their consumers by reading consumer snapshots. This is the linchpin: provider-side analysis = read each linked repo's lock file, look at its `consumes`, match against my changed contract ids.

### 2. Linked snapshot resolver (`impact_agent/linker/resolver.py`)

```python
def resolve_snapshot(repo: LinkedRepo, cache_dir: Path) -> LinkedSnapshot | SnapshotMissing
```

Resolution order:
1. **Local path** (`repo.path`): read `.impact-agent/contracts/contracts.lock.json` directly. Record the repo's current branch + commit for the report. Warn (not fail) if the linked repo's working tree is dirty.
2. **Remote fallback** (`repo.remote` set, local path missing/has no snapshot): fetch only the lock file via raw-content URL.
   - GitHub: `https://raw.githubusercontent.com/{org}/{repo}/{branch}/.impact-agent/contracts/contracts.lock.json`
   - GitLab: `/{project}/-/raw/{branch}/...`
   - Branch: try `main`, then `master`; token from env `IMPACT_AGENT_GIT_TOKEN` if set (Authorization header), otherwise unauthenticated.
   - Cache fetched files under `~/.cache/impact-agent/{repo-name}/` with the fetch timestamp; `--offline` flag uses cache only; `--refresh` bypasses cache.
3. Neither works → return `SnapshotMissing(reason)`; `analyze` lists these repos in a "Could not analyze" section and exits with at most warning severity for them (configurable later, keep simple now).

Validate lock `"version"` field; unknown major version → SnapshotMissing with reason "snapshot schema vN not supported, upgrade impact-agent".

### 3. Impact matcher (`impact_agent/linker/matcher.py`) — pure

```python
def match_impacts(
    changes: list[Change],                       # local repo's contract changes
    consumers: list[tuple[LinkedRepo, LockData]] # resolved snapshots
) -> list[Impact]

class Impact(BaseModel):
    change: Change
    repo: str                       # consumer repo name
    consumed_id: str                # contract id matched
    matched_by: str                 # which consumes pattern matched
    consumer_files: list[str]       # files in consumer that reference it, if its lock lists them (see note)
    risk: Literal["HIGH", "MEDIUM", "LOW"]
```

Matching: change.contract_id against each consumer's `consumes` patterns (exact or glob via `fnmatch`). Risk in this phase is a simple mapping — breaking → HIGH, warning → MEDIUM, info → LOW (Phase 4 replaces this with real scoring; isolate it in `risk.py` so it's swappable).

Note on `consumer_files`: if the consumer also declares the contract in its own lock (e.g., it re-extracts a copied DTO), include those file paths; otherwise leave empty — do not invent file lists.

### 4. `impact-agent analyze`

Pipeline:
1. Determine the local change set: by default, diff **current lock vs the lock at the merge-base with the default branch** (`git show origin/main:.impact-agent/contracts/contracts.lock.json`), falling back to `--since <ref>` flag or `--changes-json` (output of `update --json`) for CI flexibility. If none resolvable, analyze ALL local contracts as "current state" with `--baseline` flag required — fail with guidance otherwise.
2. Resolve all linked repos' snapshots (parallel with `concurrent.futures`, 4 workers max).
3. Run matcher → impacts.
4. Console output grouped by change, then a written markdown report (next task).
5. Exit codes per `fail_on`, considering only HIGH/MEDIUM impacts (a breaking change nobody consumes still prints, but as "no known consumers — verify before merging" and counts as warning, not breaking).

### 5. Impact report (`impact_agent/report/generator.py` + `templates/impact-report.md.j2`)

Written to `.impact-agent/reports/impact-{YYYY-MM-DD-HHMMSS}.md`, also `--output -` to stdout (for CI PR comments later):

```markdown
# Impact Report — PaymentService
Generated 2026-06-11 • baseline origin/main@a1b2c3d • 2 changes analyzed • 3 repos checked

## 🔴 BREAKING — Invoice.BillTo renamed to Payee
| Consumer | Matched contract | Risk | Files | Suggested action |
|---|---|---|---|---|
| InvoiceService | dto:...Invoice | HIGH | src/Mapping/InvoiceMap.cs | Update field mapping; regenerate client |
| ReportingService | dto:...Invoice | HIGH | — | Update report column binding |

### Suggested validation
- Contract test: deserialize a provider sample payload in each consumer.
- Search consumer for string literal "BillTo" (serialization attributes, column maps).

## Repos not analyzed
| Repo | Reason |
|---|---|
| LegacyService | no snapshot found at ../legacy-service |
```

"Suggested action" strings come from a static table keyed by `ChangeKind` (`impact_agent/report/suggestions.py`) — deterministic boilerplate; Phase 5 augments with AI.

## Testing

- **Three-repo fixture**: `tests/fixtures/multi/{payment,invoice,reporting}-service/`, each a tiny git repo with committed snapshots; invoice + reporting declare `consumes` on the payment Invoice DTO.
- Scenario test: mutate `BillTo → Payee` in payment-service, run `update` then `analyze` → assert two HIGH impacts, correct repos, exit 2.
- Glob consumption pattern test (`dto:Payments.Contracts.*`).
- Missing snapshot → listed under "not analyzed", exit not worse than 1.
- Remote fetch: unit-test URL construction + caching with `responses`/`respx` mock; no live network in tests.
- Matcher gets pure unit tests independent of the filesystem.

## Acceptance criteria

- The three-repo `BillTo → Payee` scenario produces the report table above (golden-file compare, timestamps masked).
- `analyze --offline` works from cache; `--changes-json` path works for CI.
- A breaking change with zero declared consumers downgrades to warning with the "verify before merging" note.
- mypy/ruff/pytest clean.

## Out of scope

Dependency graph/transitive impact, real risk scoring, AI recommendations, CI templates, cross-repo notifications.
