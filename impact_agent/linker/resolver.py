"""Resolve linked repos' snapshot lock files (local path first, remote fallback).

This is the only module in impact-agent allowed to touch the network, and it
only ever fetches `.impact-agent/contracts/contracts.lock.json`.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from impact_agent.config import LinkedRepo

LOCK_REL_PATH = ".impact-agent/contracts/contracts.lock.json"
_FETCH_TIMEOUT_S = 10
_TOKEN_ENV = "IMPACT_AGENT_GIT_TOKEN"


@dataclass
class LinkedSnapshot:
    repo: LinkedRepo
    lock: dict[str, Any]
    source: str  # "local" | "remote" | "cache"
    commit: str | None = None
    branch: str | None = None
    dirty: bool = False


@dataclass
class SnapshotMissing:
    repo: LinkedRepo
    reason: str


def _safe_cache_name(name: str) -> str:
    """Sanitize a repo name for use as a cache directory component.

    Prevents path traversal via a malicious `name` in config.yaml.
    """
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", name).strip(".")
    return cleaned or "_unnamed"


def default_cache_dir() -> Path:
    return Path.home() / ".cache" / "impact-agent"


def _check_lock_version(lock: dict[str, Any]) -> str | None:
    """Return an error reason if the lock schema version is unsupported."""
    from impact_agent.schema.migrations import UnsupportedSchemaError, migrate_lock

    try:
        migrated = migrate_lock(lock)
    except UnsupportedSchemaError:
        version = lock.get("version", "?")
        return f"snapshot schema v{version} not supported, upgrade impact-agent"
    if migrated is not lock:
        lock.clear()
        lock.update(migrated)
    return None


def _read_local(repo: LinkedRepo, base_dir: Path) -> LinkedSnapshot | SnapshotMissing | None:
    """Try reading the linked repo's lock file from its local path.

    Returns None when the local path/snapshot is absent (caller may fall back
    to remote), or SnapshotMissing for a present-but-invalid snapshot.
    """
    local_root = Path(repo.path)
    if not local_root.is_absolute():
        local_root = base_dir / local_root

    lock_file = local_root / LOCK_REL_PATH
    if not lock_file.is_file():
        return None

    try:
        lock: dict[str, Any] = json.loads(lock_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return SnapshotMissing(repo=repo, reason=f"unreadable snapshot at {lock_file}: {exc}")

    if reason := _check_lock_version(lock):
        return SnapshotMissing(repo=repo, reason=reason)

    commit: str | None = None
    branch: str | None = None
    dirty = False
    try:
        import git

        grepo = git.Repo(local_root, search_parent_directories=True)
        commit = grepo.head.commit.hexsha[:7]
        if not grepo.head.is_detached:
            branch = grepo.active_branch.name
        dirty = grepo.is_dirty(untracked_files=False)
    except Exception:  # noqa: BLE001 - linked repo may not be a git repo; that's fine
        pass

    return LinkedSnapshot(
        repo=repo, lock=lock, source="local", commit=commit, branch=branch, dirty=dirty
    )


def _raw_urls(remote: str) -> list[str]:
    """Build candidate raw-content URLs for the lock file (main, then master)."""
    parts = urlsplit(remote if "://" in remote else f"https://{remote}")
    host = parts.netloc
    path = parts.path.strip("/")
    if path.endswith(".git"):
        path = path[: -len(".git")]
    if not host or not path:
        return []

    urls: list[str] = []
    for branch in ("main", "master"):
        if host == "github.com":
            urls.append(f"https://raw.githubusercontent.com/{path}/{branch}/{LOCK_REL_PATH}")
        else:
            # GitLab raw-content layout (also works for self-hosted GitLab)
            urls.append(f"https://{host}/{path}/-/raw/{branch}/{LOCK_REL_PATH}")
    return urls


def _fetch_url(url: str) -> bytes:
    if not url.startswith("https://"):
        raise urllib.error.URLError("only https URLs are allowed")
    request = urllib.request.Request(url, headers={"User-Agent": "impact-agent"})
    token = os.environ.get(_TOKEN_ENV)
    if token:
        request.add_header("Authorization", f"token {token}")
    with urllib.request.urlopen(request, timeout=_FETCH_TIMEOUT_S) as resp:  # noqa: S310
        data: bytes = resp.read()
        return data


def _fetch_remote(
    repo: LinkedRepo, cache_dir: Path, *, refresh: bool
) -> LinkedSnapshot | SnapshotMissing:
    cache_file = cache_dir / _safe_cache_name(repo.name) / "contracts.lock.json"

    if not refresh and cache_file.is_file():
        try:
            lock: dict[str, Any] = json.loads(cache_file.read_text(encoding="utf-8"))
            if reason := _check_lock_version(lock):
                return SnapshotMissing(repo=repo, reason=reason)
            return LinkedSnapshot(repo=repo, lock=lock, source="cache")
        except (OSError, json.JSONDecodeError):
            pass  # fall through to a fresh fetch

    if not repo.remote:
        return SnapshotMissing(repo=repo, reason=f"no snapshot at local path '{repo.path}'")

    errors: list[str] = []
    for url in _raw_urls(repo.remote):
        try:
            data = _fetch_url(url)
            lock = json.loads(data.decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError) as exc:
            errors.append(f"{url}: {exc}")
            continue
        if reason := _check_lock_version(lock):
            return SnapshotMissing(repo=repo, reason=reason)
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(
            json.dumps(lock, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        (cache_file.parent / ".fetched_at").write_text(str(int(time.time())), encoding="utf-8")
        return LinkedSnapshot(repo=repo, lock=lock, source="remote")

    detail = "; ".join(errors) if errors else "no usable remote URL"
    return SnapshotMissing(repo=repo, reason=f"remote fetch failed: {detail}")


def resolve_snapshot(
    repo: LinkedRepo,
    base_dir: Path,
    cache_dir: Path | None = None,
    *,
    offline: bool = False,
    refresh: bool = False,
) -> LinkedSnapshot | SnapshotMissing:
    """Resolve a linked repo's snapshot: local path first, then remote raw fetch.

    `base_dir` is the root of the *local* repo; relative `repo.path` entries are
    resolved against it. With `offline=True` only the local path and cache are
    consulted. With `refresh=True` the cache is bypassed.
    """
    cache_dir = cache_dir or default_cache_dir()

    local = _read_local(repo, base_dir)
    if local is not None:
        return local

    if offline:
        cache_file = cache_dir / _safe_cache_name(repo.name) / "contracts.lock.json"
        if cache_file.is_file():
            try:
                lock: dict[str, Any] = json.loads(cache_file.read_text(encoding="utf-8"))
                if reason := _check_lock_version(lock):
                    return SnapshotMissing(repo=repo, reason=reason)
                return LinkedSnapshot(repo=repo, lock=lock, source="cache")
            except (OSError, json.JSONDecodeError) as exc:
                return SnapshotMissing(repo=repo, reason=f"corrupt cache: {exc}")
        return SnapshotMissing(
            repo=repo, reason=f"offline and no snapshot at '{repo.path}' or in cache"
        )

    return _fetch_remote(repo, cache_dir, refresh=refresh)
