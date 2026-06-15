"""Thin GitPython wrapper for all git I/O in impact-agent."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import git


class NotAGitRepoError(Exception):
    """Raised when the directory is not a git repository."""


class StaleSnapshotError(Exception):
    """Raised when the snapshot commit no longer exists in the repo history."""


@dataclass
class ChangedFiles:
    added: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    # Maps old path → new path for renames
    renamed: dict[str, str] = field(default_factory=dict)


def _open_repo(repo_root: Path) -> git.Repo:
    try:
        return git.Repo(repo_root, search_parent_directories=True)
    except git.InvalidGitRepositoryError as exc:
        raise NotAGitRepoError(
            f"'{repo_root}' is not a git repository. "
            "Run `impact-agent scan --full` to create a fresh snapshot."
        ) from exc


def current_commit(repo_root: Path) -> str | None:
    """Return the current HEAD commit short SHA, or None if no commits yet."""
    try:
        repo = _open_repo(repo_root)
        return repo.head.commit.hexsha[:7]
    except git.GitCommandError:
        return None


def is_dirty(repo_root: Path) -> bool:
    """Return True if the working tree has uncommitted changes."""
    repo = _open_repo(repo_root)
    return repo.is_dirty(untracked_files=True)


def show_file_at_ref(repo_root: Path, ref: str, rel_path: str) -> str | None:
    """Return a file's content at a given ref (`git show ref:path`), or None."""
    repo = _open_repo(repo_root)
    try:
        content: str = repo.git.show(f"{ref}:{rel_path}")
        return content
    except git.GitCommandError:
        return None


def merge_base_with_default(repo_root: Path) -> tuple[str, str] | None:
    """Find (default_branch_ref, merge_base_sha) trying origin/main, origin/master,
    main, master in order. Returns None when no candidate resolves."""
    repo = _open_repo(repo_root)
    for ref in ("origin/main", "origin/master", "main", "master"):
        try:
            base = repo.git.merge_base(ref, "HEAD").strip()
            if base:
                return ref, base
        except git.GitCommandError:
            continue
    return None


def diff_for_file(repo_root: Path, rel_path: str, max_lines: int = 200) -> str | None:
    """Unified diff for one file (working tree vs HEAD, else last commit), truncated."""
    repo = _open_repo(repo_root)
    text = ""
    try:
        text = repo.git.diff("HEAD", "--", rel_path)
        if not text.strip():
            text = repo.git.diff("HEAD~1", "HEAD", "--", rel_path)
    except git.GitCommandError:
        return None
    if not text.strip():
        return None
    lines = text.splitlines()
    if len(lines) > max_lines:
        lines = lines[:max_lines] + [f"... (truncated at {max_lines} lines)"]
    return "\n".join(lines)


def changed_files(repo_root: Path, since_commit: str) -> ChangedFiles:
    """
    Return files changed between since_commit and HEAD, merged with working-tree changes.

    Raises StaleSnapshotError if since_commit no longer exists (e.g., after rebase).
    Raises NotAGitRepoError if not a git repository.
    """
    repo = _open_repo(repo_root)

    # Verify the commit exists
    try:
        base = repo.commit(since_commit)
    except (git.BadName, git.BadObject, ValueError) as exc:
        raise StaleSnapshotError(
            f"Snapshot commit '{since_commit}' no longer exists in the repository history. "
            "Run `impact-agent scan --full` to regenerate the snapshot."
        ) from exc

    result = ChangedFiles()

    # --- Committed changes between since_commit..HEAD ---
    try:
        head = repo.head.commit
        diffs = base.diff(head, find_renames=True)
        for d in diffs:
            a: str = d.a_path or ""
            b: str = d.b_path or ""
            if d.renamed_file:
                result.renamed[a] = b
            elif d.new_file:
                result.added.append(b)
            elif d.deleted_file:
                result.deleted.append(a)
            else:
                result.modified.append(a)
    except git.GitCommandError:
        pass

    # --- Working-tree changes (staged + unstaged + untracked), working tree wins ---
    wt_added: set[str] = set()
    wt_modified: set[str] = set()
    wt_deleted: set[str] = set()

    for item in repo.index.diff(None):  # unstaged changes
        path: str = item.a_path or ""
        if item.deleted_file:
            wt_deleted.add(path)
        else:
            wt_modified.add(path)

    # R=True reverses the diff to HEAD -> index; without it GitPython reports
    # staged additions as deletions and staged deletions as additions.
    for item in repo.index.diff("HEAD", R=True):  # staged changes
        a_path: str = item.a_path or ""
        b_path: str = item.b_path or ""
        if item.new_file:
            wt_added.add(b_path)
        elif item.deleted_file:
            wt_deleted.add(a_path)
        else:
            wt_modified.add(a_path)

    for untracked in repo.untracked_files:
        wt_added.add(untracked)

    # Merge working-tree changes, working tree wins over history
    all_in_history = (
        set(result.added)
        | set(result.modified)
        | set(result.deleted)
        | set(result.renamed.keys())
        | set(result.renamed.values())
    )

    for p in wt_added - all_in_history:
        result.added.append(p)
    for p in wt_modified - all_in_history:
        result.modified.append(p)
    for p in wt_deleted:
        # working-tree deletions override history
        if p in result.modified:
            result.modified.remove(p)
        if p not in result.deleted:
            result.deleted.append(p)

    result.added = sorted(set(result.added))
    result.modified = sorted(set(result.modified))
    result.deleted = sorted(set(result.deleted))

    return result
