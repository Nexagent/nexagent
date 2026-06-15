# Copilot Instructions — Phase 2: Change Detection & Incremental Snapshot Updates

## Context

Phases 0–1 delivered: C# extractor, `Contract` models, config loader, `init`, full scan, and the dual snapshot writer (`api-contracts.md` + `contracts.lock.json`). The lock file stores the commit it was generated at.

This phase delivers the incremental loop: `impact-agent update` re-extracts **only files changed since the snapshot's commit**, the diff engine classifies contract changes (breaking / non-breaking / info, with rename detection), and a pre-commit hook keeps snapshots in sync automatically.

Read `snapshot/writer.py` and `models.py` first. Do not change lock schema fields without bumping `"version"` and writing a migration note.

## Conventions

As before. New rules:
- All git operations go through one module: `impact_agent/gitio.py` (thin GitPython wrapper) so they can be faked in tests.
- The diff engine is **pure**: `diff(old: dict[str, Contract], new: dict[str, Contract]) -> list[Change]` — no I/O, no git. Everything around it does I/O.

## Tasks

### 1. Git I/O wrapper (`impact_agent/gitio.py`)

```python
def current_commit(repo_root) -> str | None
def changed_files(repo_root, since_commit: str) -> ChangedFiles
    # ChangedFiles: added/modified/deleted/renamed (old->new) repo-relative paths
    # = git diff --name-status -M <since>..HEAD  UNION  uncommitted working-tree changes
    #   (staged + unstaged + untracked), de-duplicated with working tree winning
def is_dirty(repo_root) -> bool
```

Edge cases to handle explicitly: `since_commit` no longer exists (rebased/squashed) → raise `StaleSnapshotError`; repo not a git repo → raise `NotAGitRepoError`. Both errors must tell the user to run `impact-agent scan --full`.

### 2. `impact-agent update`

Algorithm:

1. Load config + existing lock file (missing lock → instruct to run `scan --full`, exit 2).
2. `changed = changed_files(root, lock.commit)`; intersect each bucket with `contract_sources` globs (use `pathmatch` against the same glob set as the scanner — factor glob matching into a shared helper).
3. If intersection is empty: print "Contracts up to date", exit 0, **do not rewrite files** (preserves timestamps and avoids noisy diffs).
4. Re-extract contracts from added+modified+rename-targets; build `new_contracts` = old lock contracts minus (contracts whose `file` is in deleted/rename-sources/modified) plus freshly extracted ones.
   - Important: a modified file may have *dropped* a class — removal is detected because we rebuild that file's contribution from scratch, not by merging.
5. Run the diff engine (old lock vs new map) → `list[Change]`.
6. Write both snapshot files with the new HEAD commit (if working tree is dirty, store HEAD but add `"dirty": true` to the lock; document that the next clean commit corrects it).
7. Print a change summary (see §4) and exit: 0 = no contract changes or info-only, 1 = non-breaking changes, 2 = breaking changes (respect `settings.fail_on`: `never` always exits 0; `warning` exits non-zero on warnings+breaking; `breaking` only on breaking).

`--full` flag delegates to the Phase 1 full scan path but still runs the diff against the previous lock so the user gets a change summary.

### 3. Diff engine (`impact_agent/diff/engine.py`)

```python
class ChangeKind(StrEnum):
    CONTRACT_ADDED = "contract_added"            # info
    CONTRACT_REMOVED = "contract_removed"        # breaking
    PROPERTY_ADDED_OPTIONAL = "prop_added_opt"   # non-breaking
    PROPERTY_ADDED_REQUIRED = "prop_added_req"   # breaking
    PROPERTY_REMOVED = "prop_removed"            # breaking
    PROPERTY_TYPE_CHANGED = "prop_type_changed"  # breaking
    PROPERTY_NULLABILITY_TIGHTENED = "..."       # breaking (nullable -> non-nullable)
    PROPERTY_NULLABILITY_RELAXED = "..."         # non-breaking
    PROBABLE_RENAME = "probable_rename"          # breaking, special-cased
    ENDPOINT_ROUTE_CHANGED = "endpoint_route"    # breaking
    ENDPOINT_REMOVED = "endpoint_removed"        # breaking
    REQUEST_TYPE_CHANGED = "request_type"        # breaking
    RESPONSE_TYPE_CHANGED = "response_type"      # warning

class Severity(StrEnum):
    BREAKING = "breaking"; WARNING = "warning"; INFO = "info"

class Change(BaseModel):
    kind: ChangeKind
    severity: Severity
    contract_id: str
    detail: str                # human sentence: "Invoice.BillTo renamed to Payee"
    old: str | None = None     # e.g. old property name/type
    new: str | None = None
```

**Rename heuristic** (this powers the flagship `BillTo → Payee` scenario): within one contract, after computing removed-set and added-set of properties, pair any removed property with an added property of **identical type + nullability + required** flags. Each such pair becomes one `PROBABLE_RENAME` (severity breaking) instead of a remove + add. If multiple candidates match, do not guess — emit plain remove/add changes and add a note listing candidates. Contract-level renames: a removed contract and an added contract with identical property sets → `PROBABLE_RENAME` at contract level.

Skip-list: changes where only `file` moved (same `content_hash`) → emit nothing (file moves are not contract changes).

### 4. Console summary (`impact_agent/report/console.py`)

```
impact-agent update
✔ 2 contract files changed since a1b2c3d

BREAKING  Invoice: property 'BillTo' renamed to 'Payee' (probable rename)
INFO      PaymentReceipt: new contract added

Snapshot updated: .impact-agent/contracts/{api-contracts.md, contracts.lock.json}
```

Severity-sorted (breaking first), plain ASCII fallback when not a TTY, `--json` flag prints the `list[Change]` as JSON for tooling.

### 5. Git hooks (`impact_agent/hooks/`)

`impact-agent install-hooks`:
- Writes `.git/hooks/pre-commit` (or appends a clearly delimited block if the hook exists — `# >>> impact-agent >>>` / `# <<< impact-agent <<<`).
- Hook body: run `impact-agent update --quiet`; if snapshot files changed, `git add` them so they ride along with the commit; never block the commit in the hook itself unless `fail_on=breaking` AND the change set contains breaking changes — in that case print the summary and exit 1 (developer can re-commit with `--no-verify` consciously).
- `impact-agent uninstall-hooks` removes only the delimited block.
- Detect and support `core.hooksPath` if set; otherwise default location.

## Testing

- Build tests on **real temporary git repos** (`tmp_path` + GitPython): commit fixture repo, snapshot, then mutate files and assert.
- Scenarios (each its own test): rename property (→ exactly one PROBABLE_RENAME), change type, delete a DTO file, add optional property, add `required` property, move file without content change (→ no changes), modified file that drops one of two classes (→ CONTRACT_REMOVED), ambiguous rename (two same-typed removed props) → falls back to remove/add with note.
- StaleSnapshotError path: snapshot commit garbage → friendly message, exit 2.
- Hook test: install, commit a DTO change via `repo.git.commit` and assert snapshot files are part of the commit.
- Diff engine gets direct pure unit tests with hand-built Contract dicts — fast path, no git.

## Acceptance criteria

- Renaming `BillTo` → `Payee` and running `update` yields the exact summary line shown in §4 and exit code 2.
- `update` on unchanged repo touches no files and exits 0.
- Hook installs/uninstalls idempotently; snapshots travel with commits.
- mypy/ruff/pytest clean.

## Out of scope

Linked-repo reading, cross-repo analysis, dependency graph, markdown impact reports, AI.
