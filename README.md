# impact-agent

Cross-repository impact analysis for .NET/C# services.

> 🤖 This codebase was generated with **GitHub Copilot** using **Claude**.
> Contributor guidance for Copilot lives in [`.github/copilot-instructions.md`](.github/copilot-instructions.md).

Each repository carries a generated, version-controlled **contract snapshot**
(`.impact-agent/contracts/api-contracts.md` + `contracts.lock.json`). The agent
updates the snapshot only when API contracts change and compares snapshots
across linked repositories to surface breaking-change warnings — without
scanning entire codebases on every run.

**No telemetry. No phoning home.** All analysis is local; the only network
access is the opt-in fetch of linked repos' snapshot files and opt-in
notifications, and the opt-in AI advisory layer.

## Quickstart

```bash
pipx install impact-agent          # recommended (or: pip install impact-agent)
cd my-service
impact-agent init                  # interactive: name, globs, linked repos
git add .impact-agent && git commit -m "chore: add contract snapshot"
impact-agent install-hooks         # snapshot travels with every commit
# ... rename a DTO property ...
impact-agent update                # classifies the change (probable rename!)
impact-agent analyze               # who downstream breaks, with risk levels
impact-agent graph                 # Mermaid dependency diagram
```

## Commands

| Command | Purpose |
|---|---|
| `init` | Interactive setup: config, folders, first snapshot. Flags: `--name`, `--sources`, `--link Name:path`, `--yes`, `--force` |
| `scan --full` | Full rescan, regenerates both snapshot files |
| `update` | Incremental snapshot refresh from `git diff` since the stored commit |
| `update --check` | CI drift gate: exit 3 if committed snapshots are stale |
| `update --json` | Emit the change list as JSON (feed to `analyze --changes-json`) |
| `analyze` | Cross-repo impact: matches local changes against linked repos' `consumes` declarations; writes a markdown report. Flags: `--since`, `--changes-json`, `--baseline`, `--offline`, `--refresh`, `--no-transitive`, `--verbose`, `--ai`, `--output`, `--output-format github` |
| `graph` | Dependency graph as Mermaid markdown (`--format json` for tooling, `--focus <contract-id>` for one contract's tree) |
| `ci` | Composite for pipelines: drift gate + analyze, no prompts |
| `notify --report <path>` | Post-merge: open idempotent GitHub issues in impacted consumer repos / Slack summary (`--dry-run` to preview) |
| `install-hooks` / `uninstall-hooks` | Pre-commit hook that keeps snapshots in sync |

## Exit codes (stable contract)

| Code | Meaning |
|---|---|
| 0 | Clean |
| 1 | Warnings (medium-risk impacts, unconsumed breaking changes, unresolvable linked repos) |
| 2 | Breaking (high-risk impacts), honoring `settings.fail_on` |
| 3 | Snapshot drift (`update --check` / `ci`) |
| 4 | Config or usage error |

## Configuration (`.impact-agent/config.yaml`)

```yaml
project:
  name: PaymentService
  language: csharp
  contract_sources:
    - "src/**/Dtos/**/*.cs"
    - "src/**/Contracts/**/*.cs"
    - "src/**/Controllers/**/*.cs"
    - "src/**/Events/**/*.cs"

linked_repos:
  - name: InvoiceService
    path: ../invoice-service        # local clone; remote raw-fetch fallback
    remote: https://github.com/org/invoice-service
    relationship: consumer          # consumer | provider | both

consumes:                           # declared on the *consumer* side
  - from: PaymentService
    contracts:
      - "dto:Payments.Contracts.Invoice"
      - "dto:Payments.Contracts.*"  # globs allowed
    via: nuget:Payments.Contracts   # optional; pinned packages lower risk score

settings:
  snapshot_dir: .impact-agent/contracts
  report_dir: .impact-agent/reports
  fail_on: breaking                 # breaking | warning | never
  max_depth: 3                      # transitive impact propagation cap

ai:                                 # optional, default OFF
  enabled: false
  provider: anthropic
  model: claude-sonnet-4-20250514
  max_context_files: 6
  redact_paths: []                  # globs never sent to the AI provider

notifications:                      # optional, post-merge only
  on: merge_breaking
  channels:
    - type: github_issue
      labels: [impact-agent, breaking-change]
    - type: slack_webhook
      url_env: IMPACT_AGENT_SLACK_WEBHOOK
```

Environment variables: `IMPACT_AGENT_GIT_TOKEN` (remote snapshot fetch +
GitHub issue notifications), `ANTHROPIC_API_KEY` (AI advice; never read from
config files), `IMPACT_AGENT_SLACK_WEBHOOK` (or any name referenced by
`url_env`).

## CI setup

Copy `ci/github/impact-analysis.yml` into `.github/workflows/` (GitHub) or
include `ci/gitlab/.impact-agent.gitlab-ci.yml` (GitLab). On every PR the
pipeline runs the drift gate plus `analyze` and maintains **one sticky
comment** with the impact report. See the templates for required permissions.

## AI assistance (optional)

`pip install impact-agent[ai]`, set `ANTHROPIC_API_KEY`, then `analyze --ai`
(or `ai.enabled: true`). The AI layer is strictly advisory: it adds remediation
plans, test-case suggestions, and rename confirmations to the report, but
**never changes severities, risk scores, or exit codes**. Context sent is
bounded to lock-file entries and the changed file's diff hunk; `redact_paths`
globs are never sent.

## Risk model

Deterministic 0–100 score, bucketed HIGH ≥ 70 / MEDIUM ≥ 40 / LOW: change
severity (50/25/5) + direct consumer count (0/15/25) + transitive consumers
(+10) + contract kind (endpoint/event +10, DTO +5) − versioned package pin
(−10). `analyze --verbose` prints the factor breakdown per impact.

## Troubleshooting

- **"Snapshot commit ... no longer exists"** — history was rebased/squashed;
  run `impact-agent scan --full`.
- **"Could not determine a baseline"** — no merge-base with `origin/main`;
  pass `--since <ref>`, `--changes-json <file>`, or `--baseline`. In CI use
  `fetch-depth: 0`.
- **"snapshot schema vN not supported"** — the snapshot was written by a newer
  impact-agent; upgrade (`pipx upgrade impact-agent`). Older v1 snapshots are
  migrated automatically.
- **`update --check` fails in CI** — run `impact-agent update` locally and
  commit `.impact-agent/contracts`.

## Development

```bash
pip install -e ".[dev]"
pytest                       # all tests; no network, no live AI calls
mypy impact_agent            # strict
ruff check .
python scripts/bench.py 2000 # performance check
```

## Roadmap (out of scope today)

Additional language extractors (TypeScript/Node.js, Java), automatic
consumption detection from `using` analysis, IDE extension, OpenAPI/AsyncAPI
ingestion as an alternative contract source.

---

Generated with GitHub Copilot using Claude. Phase-by-phase build instructions
are in `docs/phases/PHASE-0.COPILOT.md` … `PHASE-6.COPILOT.md`.
