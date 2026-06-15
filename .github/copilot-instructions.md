# Copilot Instructions — impact-agent

> This codebase was generated with **GitHub Copilot** using **Claude**.

impact-agent is a Python CLI for cross-repository contract impact analysis of
.NET/C# services. Each repo carries a generated snapshot pair
(`.impact-agent/contracts/api-contracts.md` + `contracts.lock.json`); the agent
diffs snapshots across linked repos to surface breaking-change warnings.

The original phase-by-phase build instructions live in
`docs/phases/PHASE-0.COPILOT.md` … `PHASE-6.COPILOT.md`. All seven phases are
implemented (v1.0.0). Read `docs/architecture.md` for the overall design.

## Conventions (apply to every change)

- Python 3.11+, typer / pydantic v2 / GitPython / Jinja2 / tree-sitter / networkx.
- `mypy --strict` and `ruff check .` must stay clean; run `pytest` before
  considering any change done. No network and no live AI calls in tests.
- **Deterministic output everywhere**: sorted keys, sorted contract ids,
  byte-identical re-runs (clean git diffs are a product feature).
- The markdown and the lock file are rendered from the same in-memory object in
  the same call (`snapshot/writer.py: render_snapshot`) — never write one
  without the other.
- All git operations go through `impact_agent/gitio.py`. Beware: GitPython's
  `index.diff("HEAD")` has reversed add/delete semantics — `gitio.py` uses
  `R=True` deliberately; do not "simplify" it away.
- The diff engine (`diff/engine.py`) is pure: no I/O, no git.
- Network access is allowed **only** in `impact_agent/linker/` (HTTPS-only,
  fetches just the lock file) and `impact_agent/notify.py`. Tokens come from
  environment variables only, never from config files.

## Hard rules

- **Exit-code contract is frozen**: 0 clean • 1 warnings • 2 breaking •
  3 snapshot drift • 4 config/usage error. Never change these.
- **Lock schema** is v2; any shape change requires bumping
  `schema/migrations.py: CURRENT_LOCK_VERSION` plus a migration function.
  Note `migrate_lock` may return the caller's same dict object — don't
  `clear()+update()` it blindly.
- **AI is advisory only**: nothing under `impact_agent/ai/` may change
  severities, risk scores, or exit codes. The base install must work without
  the `anthropic` package (lazy import, `[ai]` extra).
- Config-supplied paths (`snapshot_dir`, `report_dir`) are validated against
  path traversal in `config.py` — keep that validation on any new
  config-supplied path or repo name (see `linker/resolver.py:_safe_cache_name`).
- Golden fixtures (`tests/fixtures/golden/`) embed `tool_version` and the lock
  `version` — regenerate them when bumping either.
- Cross-repo logic operates on lock-file JSON only; never parse the generated
  markdown.

## Layout

| Path | Role |
|---|---|
| `impact_agent/cli.py` | typer commands: init, scan, update, analyze, graph, ci, notify, hooks |
| `impact_agent/extractor/csharp.py` | tree-sitter C# extraction (DTOs, controllers, events; BOM/UTF-16 aware) |
| `impact_agent/snapshot/` | scanner (glob + dedupe + parallel), writer (atomic, locked), reader (migrating) |
| `impact_agent/diff/engine.py` | pure change classification + rename heuristics |
| `impact_agent/linker/` | resolver (linked snapshots), matcher (impacts), risk (scoring) |
| `impact_agent/graph/` | networkx builder, transitive propagation, Mermaid export |
| `impact_agent/report/` | console summary, markdown report generator, static suggestions |
| `impact_agent/ai/` | optional advisory layer (provider, context, advisor, rename check) |
| `impact_agent/analysis.py` | the analyze pipeline gluing the above together |
