"""Phase 3: linked snapshot resolver — local reads, URL construction, cache, offline."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from impact_agent.config import LinkedRepo
from impact_agent.linker import resolver
from impact_agent.linker.resolver import (
    LinkedSnapshot,
    SnapshotMissing,
    _raw_urls,
    _safe_cache_name,
    resolve_snapshot,
)

LOCK: dict[str, Any] = {"version": "2", "consumes": [], "contracts": {}}


def _write_local_snapshot(root: Path, lock: dict[str, Any] | None = None) -> None:
    contracts_dir = root / ".impact-agent" / "contracts"
    contracts_dir.mkdir(parents=True)
    (contracts_dir / "contracts.lock.json").write_text(
        json.dumps(lock or LOCK), encoding="utf-8"
    )


def test_local_path_resolution(tmp_path: Path) -> None:
    linked_root = tmp_path / "invoice-service"
    linked_root.mkdir()
    _write_local_snapshot(linked_root)

    repo = LinkedRepo(name="InvoiceService", path="invoice-service")
    result = resolve_snapshot(repo, tmp_path, cache_dir=tmp_path / "cache")
    assert isinstance(result, LinkedSnapshot)
    assert result.source == "local"
    assert result.lock["version"] == "2"


def test_local_v1_lock_auto_migrates(tmp_path: Path) -> None:
    linked_root = tmp_path / "legacy"
    linked_root.mkdir()
    _write_local_snapshot(linked_root, {"version": "1", "contracts": {}})

    repo = LinkedRepo(name="Legacy", path="legacy")
    result = resolve_snapshot(repo, tmp_path, cache_dir=tmp_path / "cache")
    assert isinstance(result, LinkedSnapshot)
    assert result.lock["version"] == "2"
    assert result.lock["consumes"] == []


def test_future_schema_version_rejected(tmp_path: Path) -> None:
    linked_root = tmp_path / "future"
    linked_root.mkdir()
    _write_local_snapshot(linked_root, {"version": "99", "contracts": {}})

    repo = LinkedRepo(name="Future", path="future")
    result = resolve_snapshot(repo, tmp_path, cache_dir=tmp_path / "cache")
    assert isinstance(result, SnapshotMissing)
    assert "not supported" in result.reason


def test_missing_local_no_remote(tmp_path: Path) -> None:
    repo = LinkedRepo(name="Ghost", path="nope")
    result = resolve_snapshot(repo, tmp_path, cache_dir=tmp_path / "cache")
    assert isinstance(result, SnapshotMissing)


def test_github_raw_url_construction() -> None:
    urls = _raw_urls("https://github.com/org/invoice-service")
    assert urls[0] == (
        "https://raw.githubusercontent.com/org/invoice-service/main/"
        ".impact-agent/contracts/contracts.lock.json"
    )
    assert "/master/" in urls[1]


def test_github_raw_url_strips_dot_git() -> None:
    urls = _raw_urls("https://github.com/org/repo.git")
    assert "/org/repo/main/" in urls[0]


def test_gitlab_raw_url_construction() -> None:
    urls = _raw_urls("https://gitlab.example.com/group/project")
    assert urls[0] == (
        "https://gitlab.example.com/group/project/-/raw/main/"
        ".impact-agent/contracts/contracts.lock.json"
    )


def test_remote_fetch_caches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_fetch(url: str) -> bytes:
        calls.append(url)
        return json.dumps(LOCK).encode("utf-8")

    monkeypatch.setattr(resolver, "_fetch_url", fake_fetch)

    repo = LinkedRepo(
        name="InvoiceService", path="missing", remote="https://github.com/org/invoice-service"
    )
    cache = tmp_path / "cache"

    first = resolve_snapshot(repo, tmp_path, cache_dir=cache)
    assert isinstance(first, LinkedSnapshot)
    assert first.source == "remote"
    assert len(calls) == 1
    assert (cache / "InvoiceService" / "contracts.lock.json").is_file()

    # Second resolve uses the cache, no new fetch
    second = resolve_snapshot(repo, tmp_path, cache_dir=cache)
    assert isinstance(second, LinkedSnapshot)
    assert second.source == "cache"
    assert len(calls) == 1

    # --refresh bypasses the cache
    third = resolve_snapshot(repo, tmp_path, cache_dir=cache, refresh=True)
    assert isinstance(third, LinkedSnapshot)
    assert third.source == "remote"
    assert len(calls) == 2


def test_offline_uses_cache_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(url: str) -> bytes:
        raise AssertionError("network access attempted in offline mode")

    monkeypatch.setattr(resolver, "_fetch_url", explode)

    repo = LinkedRepo(name="X", path="missing", remote="https://github.com/org/x")
    cache = tmp_path / "cache"

    # no cache yet -> missing
    result = resolve_snapshot(repo, tmp_path, cache_dir=cache, offline=True)
    assert isinstance(result, SnapshotMissing)
    assert "offline" in result.reason

    # seed cache, then offline resolve succeeds
    (cache / "X").mkdir(parents=True)
    (cache / "X" / "contracts.lock.json").write_text(json.dumps(LOCK), encoding="utf-8")
    result = resolve_snapshot(repo, tmp_path, cache_dir=cache, offline=True)
    assert isinstance(result, LinkedSnapshot)
    assert result.source == "cache"


def test_cache_name_sanitized_against_traversal() -> None:
    assert "/" not in _safe_cache_name("../../evil")
    assert "\\" not in _safe_cache_name("..\\..\\evil")
    assert _safe_cache_name("../../evil") != ""
    assert not _safe_cache_name("...").startswith(".")


def test_fetch_rejects_non_https() -> None:
    import urllib.error

    with pytest.raises(urllib.error.URLError):
        resolver._fetch_url("http://github.com/x")
