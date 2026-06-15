"""The `impact-agent analyze` pipeline: changes -> linked snapshots -> impacts -> report."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import typer

from impact_agent.config import ProjectConfig
from impact_agent.diff.engine import Change, ChangeKind, Severity, diff
from impact_agent.gitio import NotAGitRepoError, merge_base_with_default, show_file_at_ref
from impact_agent.graph.builder import build_graph
from impact_agent.graph.mermaid import focused_subgraph, mermaid_repo_graph
from impact_agent.graph.propagate import TransitiveImpact, propagate
from impact_agent.linker.matcher import Impact, match_impacts
from impact_agent.linker.resolver import LinkedSnapshot, SnapshotMissing, resolve_snapshot
from impact_agent.linker.risk import score_risk
from impact_agent.models import ContractKind
from impact_agent.report.generator import (
    build_change_groups,
    generate_report,
    report_path,
)
from impact_agent.snapshot.reader import contracts_from_lock, lock_rel_path, read_lock

# Stable exit-code contract: 0 clean, 1 warnings, 2 breaking, 3 drift, 4 config/usage.
EXIT_CLEAN = 0
EXIT_WARNINGS = 1
EXIT_BREAKING = 2
EXIT_DRIFT = 3
EXIT_USAGE = 4

_GITHUB_COMMENT_LIMIT = 65000
_GITHUB_MARKER = "<!-- impact-agent -->"


def determine_changes(
    repo_root: Path,
    config: ProjectConfig,
    current_lock: dict[str, Any],
    *,
    since: str | None,
    changes_json: Path | None,
    baseline_all: bool,
) -> tuple[list[Change], str] | None:
    """Determine the local change set and a human-readable baseline description.

    Returns None when no baseline is resolvable (and baseline_all is False).
    """
    if changes_json is not None:
        raw = json.loads(changes_json.read_text(encoding="utf-8"))
        return [Change.model_validate(item) for item in raw], f"changes from {changes_json.name}"

    current_contracts = contracts_from_lock(current_lock)
    rel = lock_rel_path(config)

    refs_to_try: list[tuple[str, str]] = []
    if since is not None:
        refs_to_try.append((since, since))
    else:
        try:
            mb = merge_base_with_default(repo_root)
        except NotAGitRepoError:
            mb = None
        if mb is not None:
            branch, base_sha = mb
            refs_to_try.append((base_sha, f"{branch}@{base_sha[:7]}"))

    for ref, desc in refs_to_try:
        try:
            old_text = show_file_at_ref(repo_root, ref, rel)
        except NotAGitRepoError:
            old_text = None
        if old_text is None:
            continue
        try:
            old_lock = json.loads(old_text)
        except json.JSONDecodeError:
            continue
        old_contracts = contracts_from_lock(old_lock)
        return diff(old_contracts, current_contracts), desc

    if baseline_all:
        changes = [
            Change(
                kind=ChangeKind.CONTRACT_ADDED,
                severity=Severity.INFO,
                contract_id=cid,
                detail=f"Contract '{cid}' (current state)",
            )
            for cid in sorted(current_contracts)
        ]
        return changes, "all current contracts (--baseline)"

    return None


def resolve_all_snapshots(
    repo_root: Path,
    config: ProjectConfig,
    *,
    offline: bool,
    refresh: bool,
) -> tuple[list[LinkedSnapshot], list[SnapshotMissing]]:
    """Resolve every linked repo's snapshot, max 4 workers in parallel."""
    resolved: list[LinkedSnapshot] = []
    missing: list[SnapshotMissing] = []
    if not config.linked_repos:
        return resolved, missing

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(
                lambda repo: resolve_snapshot(
                    repo, repo_root, offline=offline, refresh=refresh
                ),
                config.linked_repos,
            )
        )
    for result in results:
        if isinstance(result, LinkedSnapshot):
            resolved.append(result)
        else:
            missing.append(result)
    return resolved, missing


def _contract_kinds(*locks: dict[str, Any]) -> dict[str, ContractKind]:
    kinds: dict[str, ContractKind] = {}
    for lock in locks:
        for cid, entry in (lock.get("contracts") or {}).items():
            if isinstance(entry, dict) and entry.get("kind") in list(ContractKind):
                kinds[cid] = ContractKind(entry["kind"])
    return kinds


def rescore_impacts(
    impacts: list[Impact],
    transitive: list[TransitiveImpact],
    contract_kinds: dict[str, ContractKind],
) -> None:
    """Replace naive risk with the deterministic Phase 4 scoring model, in place."""
    consumers_per_change: dict[int, set[str]] = {}
    for impact in impacts:
        consumers_per_change.setdefault(id(impact.change), set()).add(impact.repo)

    transitive_contracts = {t.contract_id for t in transitive if t.depth >= 2}

    for impact in impacts:
        result = score_risk(
            impact.change,
            direct_consumers=len(consumers_per_change.get(id(impact.change), set())),
            has_transitive=impact.change.contract_id in transitive_contracts,
            contract_kind=contract_kinds.get(impact.consumed_id),
            via_package=impact.via is not None,
        )
        impact.risk = result.level
        impact.risk_factors = result.factors


def exit_code_for(
    config: ProjectConfig,
    impacts: list[Impact],
    changes: list[Change],
    missing: list[SnapshotMissing],
) -> int:
    """Exit policy: only HIGH/MEDIUM impacts gate; unconsumed breaking = warning."""
    high = any(i.risk == "HIGH" for i in impacts)
    medium = any(i.risk == "MEDIUM" for i in impacts)
    consumed_changes = {id(i.change) for i in impacts}
    unconsumed_breaking = any(
        c.severity == Severity.BREAKING and id(c) not in consumed_changes for c in changes
    )
    warning_signal = medium or unconsumed_breaking or bool(missing)

    fail_on = config.settings.fail_on
    if fail_on == "never":
        return EXIT_CLEAN
    if fail_on == "breaking":
        return EXIT_BREAKING if high else EXIT_CLEAN
    # fail_on == "warning"
    if high:
        return EXIT_BREAKING
    return EXIT_WARNINGS if warning_signal else EXIT_CLEAN


def trim_for_github(content: str) -> str:
    """Trim report to GitHub comment limits; transitive table goes first."""
    content = f"{_GITHUB_MARKER}\n{content}"
    if len(content) <= _GITHUB_COMMENT_LIMIT:
        return content

    # Drop the transitive section first
    marker = "## Transitive impact"
    idx = content.find(marker)
    if idx != -1:
        end = content.find("\n## ", idx + 1)
        trimmed = content[:idx] + (content[end + 1 :] if end != -1 else "")
        trimmed += "\n> Transitive impact table omitted (comment size limit); see CI artifact.\n"
        content = trimmed

    if len(content) > _GITHUB_COMMENT_LIMIT:
        content = (
            content[: _GITHUB_COMMENT_LIMIT - 80]
            + "\n\n> Truncated (comment size limit); see CI artifact for the full report.\n"
        )
    return content


def run_analyze(
    repo_root: Path,
    config: ProjectConfig,
    *,
    since: str | None = None,
    changes_json: Path | None = None,
    baseline_all: bool = False,
    offline: bool = False,
    refresh: bool = False,
    output: str | None = None,
    no_transitive: bool = False,
    verbose: bool = False,
    output_format: str = "markdown",
    ai: bool = False,
    ai_all: bool = False,
    ai_json: Path | None = None,
) -> int:
    """Run the full analyze pipeline. Returns the process exit code."""
    current_lock = read_lock(repo_root, config)
    if current_lock is None:
        typer.echo("No snapshot found. Run `impact-agent scan --full` first.", err=True)
        return EXIT_USAGE

    determined = determine_changes(
        repo_root,
        config,
        current_lock,
        since=since,
        changes_json=changes_json,
        baseline_all=baseline_all,
    )
    if determined is None:
        typer.echo(
            "Could not determine a baseline for comparison.\n"
            "Options: pass --since <ref>, --changes-json <file> (output of "
            "`impact-agent update --json`), or --baseline to analyze all current contracts.",
            err=True,
        )
        return EXIT_USAGE
    changes, baseline_desc = determined

    if not changes:
        typer.echo("No contract changes to analyze.")
        return EXIT_CLEAN

    resolved, missing = resolve_all_snapshots(
        repo_root, config, offline=offline, refresh=refresh
    )
    for snap in resolved:
        if snap.dirty:
            typer.echo(
                f"Warning: linked repo '{snap.repo.name}' has uncommitted changes; "
                "its snapshot may be stale.",
                err=True,
            )

    consumers = [(snap.repo, snap.lock) for snap in resolved]
    impacts = match_impacts(changes, consumers, config.project.name)

    # Dependency graph + transitive propagation
    g = build_graph(config.project.name, current_lock, consumers)
    changed_ids = sorted({c.contract_id for c in changes})
    transitive = [] if no_transitive else propagate(g, changed_ids, config.settings.max_depth)

    kinds = _contract_kinds(current_lock, *[lock for _, lock in consumers])
    rescore_impacts(impacts, transitive, kinds)

    # Console output, grouped by change
    _print_console(changes, impacts, transitive, missing, verbose=verbose)

    # AI advice (Phase 5, opt-in, advisory only)
    advice_by_change: dict[int, Any] = {}
    ai_model: str | None = None
    if ai or config.ai.enabled:
        advice_by_change, ai_model = _collect_ai_advice(
            repo_root, config, changes, impacts, ai_all=ai_all, ai_json=ai_json
        )

    # Markdown report
    mermaid_by_contract: dict[str, str] = {}
    for change in changes:
        if change.severity == Severity.BREAKING:
            sub = focused_subgraph(g, change.contract_id)
            if sub.number_of_edges() > 0:
                mermaid_by_contract[change.contract_id] = mermaid_repo_graph(
                    sub, config.project.name
                )

    groups = build_change_groups(changes, impacts, kinds, mermaid_by_contract)
    for group in groups:
        group.ai_advice = advice_by_change.get(id(group.change))

    not_analyzed = [(m.repo.name, m.reason) for m in missing]
    content = generate_report(
        config.project.name,
        baseline_desc,
        groups,
        transitive,
        not_analyzed,
        repos_checked=len(resolved) + len(missing),
        ai_model=ai_model,
    )
    if output_format == "github":
        content = trim_for_github(content)

    if output == "-":
        typer.echo(content)
    else:
        out_path = Path(output) if output else report_path(repo_root, config)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(content, encoding="utf-8")
        typer.echo(f"\nImpact report written: {out_path}")

    return exit_code_for(config, impacts, changes, missing)


def _print_console(
    changes: list[Change],
    impacts: list[Impact],
    transitive: list[TransitiveImpact],
    missing: list[SnapshotMissing],
    *,
    verbose: bool,
) -> None:
    order = {Severity.BREAKING: 0, Severity.WARNING: 1, Severity.INFO: 2}
    label = {Severity.BREAKING: "BREAKING", Severity.WARNING: "WARNING", Severity.INFO: "INFO"}

    typer.echo("")
    for change in sorted(changes, key=lambda c: (order[c.severity], c.contract_id)):
        typer.echo(f"{label[change.severity]:<9} {change.detail}")
        change_impacts = [i for i in impacts if i.change == change]
        for impact in change_impacts:
            line = f"  → {impact.repo} ({impact.risk}) consumes {impact.consumed_id}"
            typer.echo(line)
            if verbose and impact.risk_factors:
                factors = ", ".join(
                    f"{k}={'+' if v >= 0 else ''}{v}" for k, v in impact.risk_factors.items()
                )
                typer.echo(f"      risk factors: {factors}")
        if change.severity == Severity.BREAKING and not change_impacts:
            typer.echo("  → no known consumers — verify before merging")

    deep = [t for t in transitive if t.depth >= 2]
    if deep:
        typer.echo("")
        for t in deep:
            typer.echo(
                f"POTENTIAL  {t.repo} (depth {t.depth}) via {t.via_contract}: "
                + " → ".join(t.path)
            )

    if missing:
        typer.echo("")
        for m in missing:
            typer.echo(f"NOT ANALYZED  {m.repo.name}: {m.reason}", err=True)


def _collect_ai_advice(
    repo_root: Path,
    config: ProjectConfig,
    changes: list[Change],
    impacts: list[Impact],
    *,
    ai_all: bool,
    ai_json: Path | None,
) -> tuple[dict[int, Any], str | None]:
    """Generate advisory AI recommendations; never affects severities or exit codes."""
    from impact_agent.ai.advisor import advise_changes
    from impact_agent.ai.provider import get_provider

    provider = get_provider(config)
    if provider is None:
        return {}, None

    advice_by_change = advise_changes(
        repo_root, config, changes, impacts, provider, ai_all=ai_all
    )
    if advice_by_change:
        typer.echo(f"\nAI advice attached for {len(advice_by_change)} change(s) — see report.")
    if ai_json is not None:
        payload = [a.model_dump() for a in advice_by_change.values()]
        ai_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return advice_by_change, config.ai.model
