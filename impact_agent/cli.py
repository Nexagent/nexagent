"""CLI for impact-agent."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

import typer
import yaml

from impact_agent import __version__
from impact_agent.config import (
    ConfigNotFoundError,
    ConsumesDecl,
    LinkedRepo,
    ProjectConfig,
    ProjectInfo,
    Settings,
    load_config,
)
from impact_agent.models import ContractKind

if TYPE_CHECKING:
    from impact_agent.diff.engine import Change
    from impact_agent.models import Contract
    from impact_agent.snapshot.writer import SnapshotPaths

app = typer.Typer(help="Impact analysis for .NET/C# services")


@app.callback()
def _main(
    verbose: bool = typer.Option(False, "--verbose", help="Debug-level logging"),
    quiet: bool = typer.Option(False, "--quiet", help="Errors only"),
    log_json: bool = typer.Option(False, "--log-json", help="Structured JSON log lines (CI)"),
) -> None:
    """impact-agent never sends telemetry; all logging is local."""
    import logging

    level = logging.DEBUG if verbose else logging.ERROR if quiet else logging.WARNING
    if log_json:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter(
                '{"time": "%(asctime)s", "level": "%(levelname)s", '
                '"logger": "%(name)s", "message": "%(message)s"}'
            )
        )
        logging.basicConfig(level=level, handlers=[handler])
    else:
        logging.basicConfig(level=level)

_DEFAULT_SOURCES = [
    "src/**/Dtos/**/*.cs",
    "src/**/Contracts/**/*.cs",
    "src/**/Controllers/**/*.cs",
    "src/**/Events/**/*.cs",
]


@app.command()
def version() -> None:
    """Print the version of impact-agent."""
    typer.echo(f"impact-agent version {__version__}")


@app.command()
def init(
    name: str | None = typer.Option(None, "--name", "-n", help="Project name"),
    sources: str | None = typer.Option(
        None, "--sources", help="Comma-separated contract source globs"
    ),
    link: list[str] | None = typer.Option(  # noqa: B008
        None, "--link", help="Link a repo as 'Name:path' (repeatable)"
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Non-interactive: accept defaults"),
    force: bool = typer.Option(False, "--force", "-f", help="Overwrite existing config"),
) -> None:
    """Initialize impact-agent in the current repository."""
    repo_root = Path.cwd()
    config_path = repo_root / ".impact-agent" / "config.yaml"

    if config_path.exists() and not force:
        typer.echo(
            "Config already exists. Use --force to overwrite.", err=True
        )
        raise typer.Exit(1)

    # --- Project name ---
    if name is None:
        if yes:
            name = repo_root.name
        else:
            name = typer.prompt("Project name", default=repo_root.name)

    # --- Contract sources ---
    if sources is not None:
        source_list = [s.strip() for s in sources.split(",") if s.strip()]
    elif yes:
        source_list = list(_DEFAULT_SOURCES)
    else:
        default_str = ", ".join(_DEFAULT_SOURCES)
        raw = typer.prompt(
            "Contract source globs (comma-separated, Enter to accept defaults)",
            default=default_str,
        )
        source_list = [s.strip() for s in raw.split(",") if s.strip()]

    # --- Linked repos ---
    linked_repos: list[LinkedRepo] = []
    if link:
        for item in link:
            repo_name, _, repo_path = item.partition(":")
            if not repo_name or not repo_path:
                typer.echo(f"Invalid --link value '{item}'; expected 'Name:path'", err=True)
                raise typer.Exit(1)
            linked_repos.append(LinkedRepo(name=repo_name.strip(), path=repo_path.strip()))
    elif not yes:
        while typer.confirm("Add a linked repository?", default=False):
            repo_name = typer.prompt("  Repository name")
            repo_path = typer.prompt("  Local path")
            repo_remote = typer.prompt("  Remote URL (optional)", default="")
            relationship = typer.prompt(
                "  Relationship (consumer/provider/both)",
                default="consumer",
            )
            while relationship not in ("consumer", "provider", "both"):
                relationship = typer.prompt(
                    "  Invalid value. Relationship (consumer/provider/both)",
                    default="consumer",
                )
            if not Path(repo_path).exists():
                typer.echo(
                    f"  Warning: path '{repo_path}' does not exist (will be recorded anyway)."
                )
            linked_repos.append(
                LinkedRepo(
                    name=repo_name,
                    path=repo_path,
                    remote=repo_remote or None,
                    relationship=relationship,
                )
            )

    # --- Consumption declarations ---
    consumes: list[ConsumesDecl] = []
    if not yes and not link:
        while typer.confirm("Declare contracts this repo consumes from another repo?",
                            default=False):
            from_repo = typer.prompt("  Provider repo name")
            patterns_raw = typer.prompt(
                "  Contract ids/patterns (comma-separated, e.g. dto:Payments.Contracts.*)"
            )
            via = typer.prompt("  Package hint (optional, e.g. nuget:Payments.Contracts)",
                               default="")
            patterns = [p.strip() for p in patterns_raw.split(",") if p.strip()]
            if patterns:
                consumes.append(
                    ConsumesDecl.model_validate(
                        {"from": from_repo, "contracts": patterns, "via": via or None}
                    )
                )

    # --- Build config ---
    config = ProjectConfig(
        project=ProjectInfo(name=name, contract_sources=source_list),
        linked_repos=linked_repos,
        consumes=consumes,
        settings=Settings(),
    )

    # --- Write config.yaml ---
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_dict = {
        "project": {
            "name": config.project.name,
            "language": config.project.language,
            "contract_sources": config.project.contract_sources,
        },
        "linked_repos": [
            {k: v for k, v in lr.model_dump().items() if v is not None}
            for lr in config.linked_repos
        ],
        "consumes": [
            {k: v for k, v in d.model_dump(by_alias=True).items() if v is not None}
            for d in config.consumes
        ],
        "settings": config.settings.model_dump(exclude={"max_depth"}),
    }
    config_path.write_text(
        yaml.safe_dump(config_dict, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    typer.echo(f"Config written to {config_path.relative_to(repo_root)}")

    # --- Create snapshot/reports directories ---
    (repo_root / config.settings.snapshot_dir).mkdir(parents=True, exist_ok=True)
    (repo_root / config.settings.report_dir).mkdir(parents=True, exist_ok=True)

    # --- Update .gitignore ---
    _ensure_gitignore_entry(repo_root, config.settings.report_dir + "/")

    # --- Run initial scan ---
    _run_scan(repo_root, config)


@app.command()
def scan(
    full: bool = typer.Option(False, "--full", help="Full scan (required)"),
) -> None:
    """Scan source files and write snapshot artifacts."""
    if not full:
        typer.echo("Use --full to run a scan.", err=True)
        raise typer.Exit(1)

    repo_root = Path.cwd()
    try:
        config = load_config(repo_root)
    except ConfigNotFoundError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc

    _run_scan(repo_root, config)


def _run_scan(repo_root: Path, config: ProjectConfig) -> None:
    """Shared scan logic used by both init and scan --full."""
    from impact_agent.snapshot.scanner import DuplicateContractError, scan_repo
    from impact_agent.snapshot.writer import SnapshotLockedError, snapshot_lock, write_snapshot

    try:
        contracts = scan_repo(repo_root, config)
    except DuplicateContractError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc

    commit = _get_commit(repo_root)
    try:
        with snapshot_lock(repo_root):
            paths = write_snapshot(repo_root, config, contracts, commit)
    except SnapshotLockedError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(4) from exc

    dtos = sum(1 for c in contracts if c.kind == ContractKind.DTO)
    endpoints = sum(1 for c in contracts if c.kind == ContractKind.ENDPOINT)
    events = sum(1 for c in contracts if c.kind == ContractKind.EVENT)

    typer.echo("\nExtracted contracts:")
    typer.echo(f"  DTOs:      {dtos}")
    typer.echo(f"  Endpoints: {endpoints}")
    typer.echo(f"  Events:    {events}")
    typer.echo("\nSnapshot written:")
    typer.echo(f"  {paths.lock.relative_to(repo_root)}")
    typer.echo(f"  {paths.markdown.relative_to(repo_root)}")


def _get_commit(repo_root: Path) -> str | None:
    """Get short commit SHA via GitPython, or None with a warning."""
    import git

    try:
        repo = git.Repo(repo_root, search_parent_directories=True)
    except git.InvalidGitRepositoryError:
        typer.echo("Warning: not a git repository; commit will be recorded as null.", err=True)
        return None
    except Exception:
        typer.echo("Warning: could not read git state; commit will be recorded as null.", err=True)
        return None
    try:
        return repo.head.commit.hexsha[:7]
    except Exception:
        typer.echo(
            "Warning: repository has no commits yet; commit will be recorded as null "
            "(run `impact-agent update` after the first commit).",
            err=True,
        )
        return None


def _ensure_gitignore_entry(repo_root: Path, entry: str) -> None:
    """Append entry to .gitignore if not already present."""
    gitignore = repo_root / ".gitignore"
    if gitignore.exists():
        content = gitignore.read_text(encoding="utf-8")
        if entry in content.splitlines():
            return
        separator = "" if content.endswith("\n") else "\n"
        gitignore.write_text(content + separator + entry + "\n", encoding="utf-8")
    else:
        gitignore.write_text(entry + "\n", encoding="utf-8")


@app.command()
def update(
    full: bool = typer.Option(False, "--full", help="Force a full scan instead of incremental"),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Suppress informational output"),
    as_json: bool = typer.Option(False, "--json", help="Print changes as JSON"),
    check: bool = typer.Option(
        False, "--check", help="Drift gate: verify committed snapshots are current (exit 3)"
    ),
) -> None:
    """Incrementally update the snapshot with files changed since last commit."""
    from impact_agent.diff.engine import diff
    from impact_agent.gitio import (
        NotAGitRepoError,
        StaleSnapshotError,
        changed_files,
        current_commit,
        is_dirty,
    )
    from impact_agent.report.console import print_changes
    from impact_agent.snapshot.scanner import DuplicateContractError, scan_repo

    repo_root = Path.cwd()

    try:
        config = load_config(repo_root)
    except ConfigNotFoundError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(4) from exc

    if check:
        raise typer.Exit(_drift_check(repo_root, config))

    lock_path = repo_root / config.settings.snapshot_dir / "contracts.lock.json"

    # A lock without a commit (init ran before the first commit) can't diff
    # incrementally — recover with a full rescan instead of erroring.
    if lock_path.exists() and not full:
        import json as _json0

        if _json0.loads(lock_path.read_text(encoding="utf-8")).get("commit") is None:
            if not quiet:
                typer.echo("Snapshot has no commit recorded; running a full rescan.")
            full = True

    # Full scan path
    if full or not lock_path.exists():
        if not lock_path.exists() and not full:
            typer.echo(
                "No snapshot found. Run `impact-agent scan --full` first.", err=True
            )
            raise typer.Exit(2)
        try:
            contracts = scan_repo(repo_root, config)
        except DuplicateContractError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(2) from exc

        # --full still diffs against the previous lock for a change summary
        old_contracts_full: dict[str, object] = {}
        if lock_path.exists():
            from impact_agent.snapshot.reader import contracts_from_lock, read_lock

            old_lock = read_lock(repo_root, config)
            if old_lock is not None:
                old_contracts_full = dict(contracts_from_lock(old_lock))

        commit = _get_commit(repo_root)
        paths = _locked_write(repo_root, config, contracts, commit)
        if old_contracts_full:
            from impact_agent.models import Contract as _Contract

            typed_old = {k: v for k, v in old_contracts_full.items() if isinstance(v, _Contract)}
            full_changes = diff(typed_old, {c.id: c for c in contracts})
            print_changes(full_changes, quiet=quiet, as_json=as_json)
            if not quiet:
                typer.echo(f"Snapshot updated: {paths.lock.relative_to(repo_root)}")
            _exit_for_changes(full_changes, config.settings.fail_on)
            raise typer.Exit(0)
        if not quiet:
            typer.echo(f"Snapshot updated: {paths.lock.relative_to(repo_root)}")
        raise typer.Exit(0)

    # Load existing lock
    import json as _json

    lock_data = _json.loads(lock_path.read_text(encoding="utf-8"))
    lock_commit: str = lock_data["commit"]  # None handled above via full rescan

    # Get changed files
    try:
        changes_fs = changed_files(repo_root, lock_commit)
    except NotAGitRepoError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    except StaleSnapshotError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc

    # Determine which changed files match contract_sources globs
    def _matches_sources(path: str) -> bool:
        return any(_glob_matches(path, pattern) for pattern in config.project.contract_sources)

    relevant_added = [p for p in changes_fs.added if _matches_sources(p)]
    relevant_modified = [p for p in changes_fs.modified if _matches_sources(p)]
    relevant_deleted = [p for p in changes_fs.deleted if _matches_sources(p)]
    relevant_renamed_src = [p for p in changes_fs.renamed if _matches_sources(p)]
    relevant_renamed_dst = [changes_fs.renamed[p] for p in relevant_renamed_src]

    if not any([relevant_added, relevant_modified, relevant_deleted, relevant_renamed_src]):
        if not quiet:
            typer.echo("Contracts up to date.")
        raise typer.Exit(0)

    if not quiet:
        n_changed = (
            len(relevant_added)
            + len(relevant_modified)
            + len(relevant_deleted)
            + len(relevant_renamed_src)
        )
        typer.echo(f"{n_changed} contract file(s) changed since {lock_commit}")

    # Build new contracts: old lock minus affected files, plus re-extracted
    from impact_agent.extractor.csharp import CSharpExtractor
    from impact_agent.models import Contract

    old_contracts: dict[str, Contract] = {
        cid: Contract.model_validate(cdata)
        for cid, cdata in lock_data.get("contracts", {}).items()
    }

    # Remove contracts from deleted/renamed-source/modified files
    files_to_rebuild = set(
        relevant_added
        + relevant_modified
        + relevant_deleted
        + relevant_renamed_src
        + relevant_renamed_dst
    )
    surviving: dict[str, Contract] = {
        cid: c for cid, c in old_contracts.items() if c.file not in files_to_rebuild
    }

    # Re-extract from added, modified, rename-targets
    extractor = CSharpExtractor()
    new_from_files: list[Contract] = []
    for rel in sorted(set(relevant_added + relevant_modified + relevant_renamed_dst)):
        fpath = repo_root / rel
        if fpath.exists():
            try:
                new_contracts_in_file = extractor.extract_file(repo_root, rel, fpath.read_bytes())
                new_from_files.extend(new_contracts_in_file)
            except Exception as exc:
                typer.echo(f"Warning: failed to extract from {rel}: {exc}", err=True)

    # Merge
    new_contracts_dict: dict[str, Contract] = dict(surviving)
    for c in new_from_files:
        new_contracts_dict[c.id] = c

    # Diff
    contract_changes = diff(old_contracts, new_contracts_dict)
    print_changes(contract_changes, since_commit=lock_commit, quiet=quiet, as_json=as_json)

    # Write updated snapshot
    dirty = is_dirty(repo_root)
    commit = current_commit(repo_root)
    paths = _locked_write(
        repo_root,
        config,
        list(new_contracts_dict.values()),
        commit,
        dirty=dirty,
    )

    if dirty:
        typer.echo("Warning: working tree is dirty; snapshot marked with current HEAD.", err=True)

    if not quiet:
        lock_rel = paths.lock.relative_to(repo_root)
        md_rel = paths.markdown.relative_to(repo_root)
        typer.echo(f"\nSnapshot updated: {lock_rel}, {md_rel}")

    # Exit code based on fail_on setting
    _exit_for_changes(contract_changes, config.settings.fail_on)


@app.command(name="install-hooks")
def install_hooks_cmd() -> None:
    """Install the impact-agent pre-commit hook."""
    from impact_agent.hooks.installer import install_hooks

    hook_file = install_hooks(Path.cwd())
    typer.echo(f"Hook installed: {hook_file}")


@app.command(name="uninstall-hooks")
def uninstall_hooks_cmd() -> None:
    """Remove the impact-agent block from the pre-commit hook."""
    from impact_agent.hooks.installer import uninstall_hooks

    removed = uninstall_hooks(Path.cwd())
    if removed:
        typer.echo("impact-agent hook block removed.")
    else:
        typer.echo("No impact-agent hook block found.")


def _glob_matches(path: str, pattern: str) -> bool:
    """
    Match a repo-relative path against a glob pattern that may contain **.

    pathlib.Path.glob and fnmatch differ: fnmatch treats ** as two *, and neither
    crosses directory separators for *. This converter builds a proper regex where
    **/ matches zero-or-more path segments and * matches within a single segment.
    """
    path = path.replace("\\", "/")
    pattern = pattern.replace("\\", "/")

    parts: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern[i : i + 3] == "**/":
            parts.append("(?:.*/)?")
            i += 3
        elif pattern[i : i + 2] == "**":
            parts.append(".*")
            i += 2
        elif pattern[i] == "*":
            parts.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(pattern[i]))
            i += 1

    return bool(re.match("^" + "".join(parts) + "$", path))


def _locked_write(
    repo_root: Path,
    config: ProjectConfig,
    contracts: list[Contract],
    commit: str | None,
    *,
    dirty: bool = False,
) -> SnapshotPaths:
    """Write the snapshot under the advisory lock; exit 4 if another run holds it."""
    from impact_agent.snapshot.writer import SnapshotLockedError, snapshot_lock, write_snapshot

    try:
        with snapshot_lock(repo_root):
            return write_snapshot(repo_root, config, contracts, commit, dirty=dirty)
    except SnapshotLockedError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(4) from exc


def _drift_check(repo_root: Path, config: ProjectConfig) -> int:
    """Drift gate: regenerate snapshots in memory and compare to committed ones.

    Ignores generated_at/commit/dirty. Returns 0 when current, 3 on drift.
    """
    import difflib
    import json as _json

    from impact_agent.snapshot.scanner import DuplicateContractError, scan_repo
    from impact_agent.snapshot.writer import render_snapshot

    snapshot_dir = repo_root / config.settings.snapshot_dir
    lock_path = snapshot_dir / "contracts.lock.json"
    md_path = snapshot_dir / "api-contracts.md"

    if not lock_path.exists() or not md_path.exists():
        typer.echo(
            "Snapshot out of date. Run: impact-agent update && git add "
            f"{config.settings.snapshot_dir}",
            err=True,
        )
        return 3

    try:
        contracts = scan_repo(repo_root, config)
    except DuplicateContractError as exc:
        typer.echo(str(exc), err=True)
        return 2

    committed_lock = _json.loads(lock_path.read_text(encoding="utf-8"))
    commit_in_lock = committed_lock.get("commit")
    fresh_lock_text, fresh_md = render_snapshot(
        config,
        contracts,
        commit_in_lock,
        generated_at=committed_lock.get("generated_at", ""),
    )
    fresh_lock = _json.loads(fresh_lock_text)

    volatile = ("generated_at", "commit", "dirty", "tool_version", "version")
    for key in volatile:
        committed_lock.pop(key, None)
        fresh_lock.pop(key, None)

    def _mask_md(text: str) -> list[str]:
        return [
            line
            for line in text.splitlines()
            if not line.startswith("> **Do not edit manually.**")
        ]

    committed_md_lines = _mask_md(md_path.read_text(encoding="utf-8"))
    fresh_md_lines = _mask_md(fresh_md)

    if committed_lock == fresh_lock and committed_md_lines == fresh_md_lines:
        typer.echo("Snapshots are up to date.")
        return 0

    diff_lines = difflib.unified_diff(
        committed_md_lines, fresh_md_lines, "committed/api-contracts.md", "fresh/api-contracts.md",
        lineterm="",
    )
    for line in diff_lines:
        typer.echo(line)
    typer.echo(
        "\nSnapshot out of date. Run: impact-agent update && git add "
        f"{config.settings.snapshot_dir}",
        err=True,
    )
    return 3


@app.command()
def analyze(
    since: str | None = typer.Option(None, "--since", help="Baseline git ref for the lock diff"),
    changes_json: Path | None = typer.Option(  # noqa: B008
        None, "--changes-json", help="Use changes from `impact-agent update --json` output"
    ),
    baseline: bool = typer.Option(
        False, "--baseline", help="No baseline: analyze all current contracts"
    ),
    offline: bool = typer.Option(False, "--offline", help="Use cached linked snapshots only"),
    refresh: bool = typer.Option(False, "--refresh", help="Bypass the linked-snapshot cache"),
    output: str | None = typer.Option(
        None, "--output", "-o", help="Report path, or '-' for stdout"
    ),
    output_format: str = typer.Option(
        "markdown", "--output-format", help="markdown | github (comment-size-limited)"
    ),
    no_transitive: bool = typer.Option(
        False, "--no-transitive", help="Skip transitive impact propagation"
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show risk factor breakdowns"),
    ai: bool = typer.Option(False, "--ai", help="Generate advisory AI recommendations"),
    ai_all: bool = typer.Option(False, "--ai-all", help="Lift the 5-change AI advice cap"),
    ai_json: Path | None = typer.Option(  # noqa: B008
        None, "--ai-json", help="Dump AI advice JSON to a file"
    ),
) -> None:
    """Analyze the impact of local contract changes on linked repositories."""
    from impact_agent.analysis import run_analyze
    from impact_agent.schema.migrations import UnsupportedSchemaError

    repo_root = Path.cwd()
    try:
        config = load_config(repo_root)
    except ConfigNotFoundError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(4) from exc

    try:
        code = run_analyze(
            repo_root,
            config,
            since=since,
            changes_json=changes_json,
            baseline_all=baseline,
            offline=offline,
            refresh=refresh,
            output=output,
            output_format=output_format,
            no_transitive=no_transitive,
            verbose=verbose,
            ai=ai,
            ai_all=ai_all,
            ai_json=ai_json,
        )
    except UnsupportedSchemaError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(4) from exc
    raise typer.Exit(code)


@app.command()
def graph(
    output_format: str = typer.Option("mermaid", "--format", help="mermaid | json"),
    output: str | None = typer.Option(None, "--output", "-o", help="Output path or '-'"),
    focus: str | None = typer.Option(
        None, "--focus", help="Subgraph for one contract id's consumer tree"
    ),
    offline: bool = typer.Option(False, "--offline", help="Use cached linked snapshots only"),
    refresh: bool = typer.Option(False, "--refresh", help="Bypass the linked-snapshot cache"),
) -> None:
    """Export the cross-repo dependency graph (Mermaid markdown or JSON)."""
    import json as _json

    import networkx as nx

    from impact_agent.analysis import resolve_all_snapshots
    from impact_agent.graph.builder import build_graph, repo_dependency_graph
    from impact_agent.graph.mermaid import focused_subgraph, mermaid_repo_graph
    from impact_agent.snapshot.reader import read_lock

    repo_root = Path.cwd()
    try:
        config = load_config(repo_root)
    except ConfigNotFoundError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(4) from exc

    lock = read_lock(repo_root, config)
    if lock is None:
        typer.echo("No snapshot found. Run `impact-agent scan --full` first.", err=True)
        raise typer.Exit(4)

    resolved, missing = resolve_all_snapshots(repo_root, config, offline=offline, refresh=refresh)
    g = build_graph(config.project.name, lock, [(s.repo, s.lock) for s in resolved])

    if output_format == "json":
        data = nx.node_link_data(g, edges="links")
        text = _json.dumps(data, indent=2, sort_keys=True, default=str) + "\n"
        if output and output != "-":
            Path(output).write_text(text, encoding="utf-8")
            typer.echo(f"Graph JSON written: {output}")
        else:
            typer.echo(text)
        raise typer.Exit(0)

    local_name = config.project.name
    if focus:
        sub = focused_subgraph(g, focus)
        mermaid = mermaid_repo_graph(sub, local_name)
        content = f"# Dependency graph — focus `{focus}`\n\n```mermaid\n{mermaid}```\n"
    else:
        rg = repo_dependency_graph(g)
        mermaid = mermaid_repo_graph(rg, local_name)
        lines = [
            f"# Dependency graph — {local_name}",
            "",
            "```mermaid",
            mermaid.rstrip("\n"),
            "```",
        ]
        # Drill-down for contracts with >= 2 consumers
        popular: list[tuple[str, list[str]]] = []
        for node, data in g.nodes(data=True):
            if data.get("ntype") != "contract" or data.get("unresolved"):
                continue
            consumers = sorted(
                {
                    r
                    for r, _, ed in g.in_edges(node, data=True)
                    if ed.get("etype") == "consumes"
                }
            )
            if len(consumers) >= 2:
                popular.append((node, consumers))
        if popular:
            lines += ["", "## Contracts with multiple consumers", ""]
            for cid, consumers in sorted(popular):
                lines.append(f"- `{cid}` ← {', '.join(consumers)}")
        if missing:
            lines += ["", "## Repos not resolved", ""]
            for m in missing:
                lines.append(f"- {m.repo.name}: {m.reason}")
        content = "\n".join(lines) + "\n"

    if output == "-":
        typer.echo(content)
    else:
        out = Path(output) if output else repo_root / config.settings.report_dir / (
            "dependency-graph.md"
        )
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(content, encoding="utf-8")
        typer.echo(f"Dependency graph written: {out}")
    raise typer.Exit(0)


@app.command()
def ci(
    output: str = typer.Option("report.md", "--output", "-o", help="Report output path"),
    output_format: str = typer.Option(
        "github", "--output-format", help="markdown | github (comment-size-limited)"
    ),
) -> None:
    """CI composite: snapshot drift gate + analyze. Never prompts.

    Exit codes: 0 clean, 1 warnings, 2 breaking, 3 snapshot drift, 4 config error.
    """
    from impact_agent.analysis import run_analyze
    from impact_agent.schema.migrations import UnsupportedSchemaError

    repo_root = Path.cwd()
    try:
        config = load_config(repo_root)
    except ConfigNotFoundError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(4) from exc

    drift = _drift_check(repo_root, config)
    if drift != 0:
        raise typer.Exit(drift)

    try:
        code = run_analyze(
            repo_root,
            config,
            output=output,
            output_format=output_format,
        )
    except UnsupportedSchemaError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(4) from exc
    raise typer.Exit(code)


@app.command()
def notify(
    report: Path = typer.Option(  # noqa: B008
        ..., "--report", help="Path to an impact report markdown file"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print notification payloads without sending"
    ),
) -> None:
    """Send breaking-change notifications to consumer repos (post-merge, opt-in)."""
    from impact_agent.notify import run_notify

    repo_root = Path.cwd()
    try:
        config = load_config(repo_root)
    except ConfigNotFoundError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(4) from exc

    raise typer.Exit(run_notify(repo_root, config, report, dry_run=dry_run))


def _exit_for_changes(changes: list[Change], fail_on: str) -> None:
    """Raise Exit with appropriate code based on fail_on setting."""
    from impact_agent.diff.engine import Severity

    if fail_on == "never":
        return

    has_breaking = any(c.severity == Severity.BREAKING for c in changes)
    has_warning = any(c.severity == Severity.WARNING for c in changes)

    if fail_on == "breaking" and has_breaking:
        raise typer.Exit(2)
    if fail_on == "warning" and (has_breaking or has_warning):
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
