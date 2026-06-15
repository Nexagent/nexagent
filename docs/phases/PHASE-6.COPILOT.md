# Copilot Instructions — Phase 6: CI/CD Integration & Hardening

## Context

The agent is functionally complete locally: snapshots, incremental updates, hooks, cross-repo analysis, dependency graph, risk scoring, optional AI advice. This phase makes it a team workflow component: CI templates, PR comments, snapshot drift enforcement, optional cross-repo notifications, performance/robustness hardening, and packaging.

## Tasks

### 1. CI-friendly command surface

- `impact-agent ci` — composite command for pipelines: `update --check` semantics + `analyze`, machine-readable outputs, no prompts ever (`CI=true` or `--non-interactive` disables all typer prompts globally — audit every prompt site).
- `impact-agent update --check` — **drift gate**: regenerate snapshots in a temp dir, compare to committed ones (ignoring `generated_at`/`commit`/`dirty`); on mismatch print a unified diff of the markdown and exit 3 with: `Snapshot out of date. Run: impact-agent update && git add .impact-agent/contracts`. This guarantees committed snapshots can never go stale.
- Stable exit code contract (document in README): 0 clean • 1 warnings • 2 breaking • 3 snapshot drift • 4 config/usage error. Never change these once released.
- `analyze --output-format github` → report markdown trimmed to GitHub comment limits (65k chars; truncate transitive tables first, link to artifact for full report).

### 2. GitHub Action (`ci/github/impact-analysis.yml` + reusable composite action)

Provide a copy-paste workflow template:

```yaml
name: Impact Analysis
on: pull_request
jobs:
  impact:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: { fetch-depth: 0 }          # merge-base needed
      - uses: actions/setup-python@v5
        with: { python-version: "3.11" }
      - run: pipx install impact-agent
      - run: impact-agent ci --output-format github --output report.md
        env:
          IMPACT_AGENT_GIT_TOKEN: ${{ secrets.GITHUB_TOKEN }}
      - if: always()
        uses: marocchino/sticky-pull-request-comment@v2   # or gh api fallback documented
        with: { path: report.md }
```

Implementation notes: the comment step must **update** a single sticky comment per PR, not append new ones (use a hidden HTML marker `<!-- impact-agent -->` if implementing via `gh api` instead of the marketplace action). Document required permissions (`pull-requests: write`). Provide the equivalent GitLab CI template (`ci/gitlab/.impact-agent.gitlab-ci.yml`) using merge request notes API.

### 3. Cross-repo notifications (opt-in)

Config:

```yaml
notifications:
  on: merge_breaking            # only fire post-merge on default branch, never on PRs
  channels:
    - type: github_issue        # opens/updates an issue in each impacted consumer repo
      labels: [impact-agent, breaking-change]
    - type: slack_webhook
      url_env: IMPACT_AGENT_SLACK_WEBHOOK
```

`impact-agent notify --report <path>` (called from a post-merge workflow): for each HIGH impact, open a GitHub issue in the consumer repo titled `[impact-agent] Breaking change in <provider>: <detail>`, body = the relevant report section; **idempotency**: search for an open issue with the same marker hash (provider commit + contract id) before creating — update instead of duplicate. Slack: one summary message per merge, not per impact. All tokens via env vars; dry-run flag prints payloads without sending.

### 4. Hardening

- **Performance**: target incremental `update` < 2s on a repo with 2,000 contract files and a 5-file change. Add a benchmark script (`scripts/bench.py`) generating a synthetic repo; parse files in a `ProcessPoolExecutor` for full scans; cache compiled tree-sitter language object at module level.
- **Concurrency safety**: snapshot writes go through write-to-temp + `os.replace` (atomic); take an advisory lock file (`.impact-agent/.lock`) around update/scan to prevent hook + manual run races; stale lock (> 10 min) is broken with a warning.
- **Lock schema versioning**: introduce `schema/migrations.py` — reading a `"version": "1"` lock when current is "2" auto-migrates in memory and rewrites on next update; unknown future version → exit 4 with upgrade guidance. Add the first real migration as a worked example even if synthetic.
- **Robust encodings**: handle BOM/UTF-16 C# files (detect via BOM sniffing before tree-sitter).
- **Logging**: `--verbose` / `--quiet`, structured `--log-json` for CI; no telemetry, no phoning home — state this in the README explicitly.
- **Windows support**: path handling already uses forward slashes in stored data — add a Windows CI job (GitHub Actions matrix) to enforce it; hooks: generate a `pre-commit` that works under Git for Windows (sh shebang, no bashisms).

### 5. Packaging & docs

- Finalize `pyproject.toml`: classifiers, `[ai]` extra, entry point, `requires-python = ">=3.11"`.
- Release workflow: tag → build (`hatch build`) → publish to internal PyPI (configurable index URL via repository secret); `pipx install impact-agent` documented as the recommended install.
- README quickstart (10 lines to first impact report), full command reference (generate from typer via `typer ... utils docs` or hand-written), exit-code table, config reference, CI setup guides, troubleshooting (stale snapshot, missing merge-base, schema version).
- `CHANGELOG.md` (Keep a Changelog format), version bumped to `1.0.0` at the end of this phase.

## Testing

- Drift gate: commit snapshot, edit a DTO without running update, `update --check` exits 3 and prints the markdown diff.
- Exit-code contract: parameterized test asserting each documented code from crafted scenarios.
- Notification idempotency: fake GitHub API (respx) — second `notify` run updates, never duplicates.
- Atomicity: kill the writer mid-write (write-temp path test) → committed snapshot remains valid JSON.
- Migration: v1 lock fixture reads cleanly under v2 code; future-version fixture exits 4.
- CI matrix: ubuntu + windows + macos, Python 3.11/3.12.
- Benchmark run in CI as a non-blocking job with the timing printed (regression visibility without flaky failures).

## Acceptance criteria

- A PR in the fixture provider repo renaming a DTO field gets exactly one sticky comment listing both consumers, updated in place on subsequent pushes.
- `update --check` reliably blocks stale snapshots in CI.
- Post-merge `notify` opens one idempotent issue per impacted consumer.
- Benchmark target met; all platforms green; version 1.0.0 published to the internal index.

## Out of scope (future roadmap, document in README)

Additional language extractors (TypeScript/Node.js, Java), automatic consumption detection from `using` analysis, IDE extension, OpenAPI/AsyncAPI spec ingestion as an alternative contract source.
