# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-06-13

### Added
- **Phase 3 — Cross-repository analysis**: `analyze` command matching local
  contract changes against linked repos' published `consumes` declarations;
  linked snapshot resolver (local path first, HTTPS raw-content fallback with
  cache, `--offline` / `--refresh`); markdown impact reports with suggested
  actions and validation steps; `consumes` block published in the lock file
  and markdown (lock schema v2).
- **Phase 4 — Dependency graph**: `graph` command (Mermaid + JSON export,
  `--focus`); transitive impact propagation (BFS, cycle-safe, `max_depth`);
  deterministic 0–100 risk scoring with explainable factor breakdowns.
- **Phase 5 — AI assistance (opt-in)**: advisory remediation plans, test-case
  suggestions, and rename confirmation via the Anthropic API (`[ai]` extra);
  bounded lock-file-based context with `redact_paths`; AI never changes
  severities, risk levels, or exit codes.
- **Phase 6 — CI/CD & hardening**: `ci` composite command; `update --check`
  drift gate (exit 3); stable exit-code contract (0/1/2/3/4); GitHub Action and
  GitLab CI templates with sticky PR comments; idempotent post-merge `notify`
  (GitHub issues + Slack); atomic snapshot writes; advisory run lock with
  stale-lock recovery; lock schema versioning with in-memory migration
  (v1 → v2); BOM/UTF-16 source handling; process-pool parsing for large full
  scans; `--verbose` / `--quiet` / `--log-json`; benchmark script.

### Fixed
- Staged (but uncommitted) contract files were misclassified by `update`
  (added↔deleted swap from GitPython's reversed `index.diff("HEAD")`).
- `snapshot_dir` / `report_dir` in config.yaml are now validated against path
  traversal (absolute paths and `..` segments rejected).
- The pre-commit hook now blocks commits on breaking changes when
  `fail_on: breaking` (bypass with `--no-verify`).
- Invalid `relationship` input during `init` re-prompts instead of crashing.

### Security
- Remote snapshot fetch restricted to HTTPS; cache directory names sanitized
  against path traversal from configured repo names; tokens accepted from
  environment variables only.

## [0.1.0] - 2026-06-11

### Added
- Phase 0–2: tree-sitter C# contract extractor (DTOs, controllers, events,
  records, nullability); `init` / `scan --full` snapshot generation
  (`api-contracts.md` + `contracts.lock.json`, deterministic output);
  incremental `update` with rename heuristics and change classification;
  pre-commit hook installer.
