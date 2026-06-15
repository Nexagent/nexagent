# Copilot Instructions — Phase 1: Contract Extraction & Snapshot Generation

## Context

Phase 0 delivered the package scaffold, pydantic `Contract` models, and a working tree-sitter C# extractor (`impact_agent/extractor/csharp.py`). Read those before writing code — do not change the `Contract` model shape without updating its tests.

This phase makes `impact-agent init` and `impact-agent scan --full` work end-to-end in a single repository: ask the developer for linked repos, create `.impact-agent/`, and generate the snapshot pair (`api-contracts.md` + `contracts.lock.json`).

## Conventions

Same as Phase 0 (Python 3.11+, typer/pydantic/GitPython/Jinja2, mypy --strict, ruff, deterministic sorted output). New rule: **the markdown and the lock file must be rendered from the same in-memory object in the same function call** — never write one without the other.

## Tasks

### 1. Config model & loader (`impact_agent/config.py`)

```python
class LinkedRepo(BaseModel):
    name: str
    path: str                      # relative or absolute local path
    remote: str | None = None
    relationship: Literal["consumer", "provider", "both"] = "consumer"

class Settings(BaseModel):
    snapshot_dir: str = ".impact-agent/contracts"
    report_dir: str = ".impact-agent/reports"
    fail_on: Literal["breaking", "warning", "never"] = "breaking"

class ProjectConfig(BaseModel):
    project: ProjectInfo           # name, language="csharp", contract_sources: list[str]
    linked_repos: list[LinkedRepo] = []
    consumes: list[str] = []       # contract ids this repo consumes from linked repos (used in Phase 3)
    settings: Settings = Settings()
```

`load_config(repo_root) -> ProjectConfig` reads `.impact-agent/config.yaml`; raise a typed `ConfigNotFoundError` with the message "Run `impact-agent init` first." Validation errors must show the YAML path of the offending field.

### 2. `impact-agent init` (in `cli.py`)

Interactive flow using typer prompts:

1. Project name — default: repo directory name.
2. Contract source globs — default `["src/**/Dtos/**/*.cs", "src/**/Contracts/**/*.cs", "src/**/Controllers/**/*.cs", "src/**/Events/**/*.cs"]`; let the user accept or replace (comma-separated input).
3. **Linked repos loop**: repeatedly ask "Add a linked repository? [y/N]" → name, local path, remote URL (optional), relationship. Validate the local path exists; if not, warn but still record it (it may be cloned later).
4. Write `config.yaml` (use `yaml.safe_dump` with `sort_keys=False` to preserve the documented order).
5. Create `.impact-agent/contracts/` and `.impact-agent/reports/`; append `.impact-agent/reports/` to the repo `.gitignore` if not present (contracts are committed, reports are not).
6. Immediately run a full scan (step 4 below) and print a summary table: counts of DTOs / endpoints / events extracted.

Also support non-interactive use for CI/tests: `impact-agent init --name X --sources "glob1,glob2" --link "InvoiceService:../invoice-service" --yes`.

Refuse to overwrite an existing config without `--force`.

### 3. Repo walker (`impact_agent/snapshot/scanner.py`)

`scan_repo(repo_root, config) -> list[Contract]`:
- Expand `contract_sources` globs (use `pathlib.Path.glob` per pattern; de-duplicate; sort).
- Skip `bin/`, `obj/`, `node_modules/`, `.impact-agent/` regardless of globs.
- Call the C# extractor per file; aggregate; detect **duplicate contract ids** (same DTO defined twice) and fail with both file paths listed.

### 4. Snapshot writer (`impact_agent/snapshot/writer.py`)

`write_snapshot(repo_root, config, contracts, commit: str | None) -> SnapshotPaths`

**Lock file** (`contracts.lock.json`):
```json
{
  "version": "1",
  "generated_at": "<UTC ISO 8601>",
  "commit": "<short sha or null if not a git repo / dirty handling in Phase 2>",
  "tool_version": "0.1.0",
  "contracts": { "<contract.id>": { ...Contract dump, sorted keys... } }
}
```
- `json.dumps(..., indent=2, sort_keys=True)` + trailing newline. Contract ids sorted.
- `generated_at` is excluded from any equality/diff logic later — keep it, but document that.

**Markdown** (`api-contracts.md`) via Jinja2 template `templates/api-contracts.md.j2`:
- Header block: project name, tool version, commit, "Do not edit manually" warning.
- Sections in fixed order: `## DTOs`, `## REST Endpoints`, `## Events / Messages`; alphabetical within each.
- DTOs/Events: a table per contract — `| Property | Type | Nullable | Required |` — preceded by `### Name  (\`file\`)`.
- Endpoints: `### VERB /route  (\`file\`)` followed by request/response lines as in the plan document.
- Omit empty sections entirely.

Get the commit via GitPython (`repo.head.commit.hexsha[:7]`); if the directory is not a git repo, write `null` and print a warning.

### 5. `impact-agent scan --full`

Loads config, runs scanner, writes both snapshot files, prints the summary table and the two file paths. Exit code 0 on success, 2 on duplicate-contract errors.

## Testing

- **End-to-end fixture repo**: build `tests/fixtures/sample_repo/` containing 2 DTOs, 1 controller (2 actions), 1 event, plus a decoy class outside the globs. Test: non-interactive `init` + scan produce exactly the expected lock JSON (compare against a checked-in golden file with `generated_at`/`commit` masked) and expected markdown (golden file, same masking).
- **Determinism**: run scan twice → byte-identical output after masking the two volatile fields. Better: make `generated_at`/`commit` injectable for tests so goldens match byte-for-byte.
- **Idempotent init**: second `init` without `--force` exits 1 with a clear message.
- Use `typer.testing.CliRunner` for CLI tests.

## Acceptance criteria

- `impact-agent init` (interactive and flag-driven) creates config + folders + first snapshot.
- `scan --full` on the fixture repo matches golden files.
- Duplicate DTO definition across two files fails with both paths shown.
- mypy/ruff/pytest clean.

## Out of scope

Incremental updates, git hooks, diff classification, linked-repo reading (config records them only), reports, AI.
