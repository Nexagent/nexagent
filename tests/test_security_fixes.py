"""Regression tests for security/correctness fixes found in the Phase 0-2 review."""

from __future__ import annotations

from pathlib import Path

import git
import pytest
import yaml

from impact_agent.config import ConfigNotFoundError, load_config
from impact_agent.gitio import changed_files


def _init_repo(path: Path) -> git.Repo:
    repo = git.Repo.init(path)
    repo.config_writer().set_value("user", "name", "Test").release()
    repo.config_writer().set_value("user", "email", "test@test.com").release()
    (path / "a.cs").write_text("// a", encoding="utf-8")
    repo.index.add(["a.cs"])
    repo.index.commit("init")
    return repo


def test_staged_new_file_is_added_not_deleted(tmp_path: Path) -> None:
    """GitPython index.diff('HEAD') has reversed semantics; staged adds must be adds."""
    repo = _init_repo(tmp_path)
    base = repo.head.commit.hexsha[:7]

    (tmp_path / "new.cs").write_text("// new", encoding="utf-8")
    repo.git.add("new.cs")

    result = changed_files(tmp_path, base)
    assert "new.cs" in result.added
    assert "new.cs" not in result.deleted


def test_staged_deletion_is_deleted_not_added(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    base = repo.head.commit.hexsha[:7]

    repo.git.rm("a.cs")

    result = changed_files(tmp_path, base)
    assert "a.cs" in result.deleted
    assert "a.cs" not in result.added


def _write_config(tmp_path: Path, snapshot_dir: str) -> None:
    cfg_dir = tmp_path / ".impact-agent"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "project": {"name": "X", "language": "csharp", "contract_sources": []},
                "settings": {"snapshot_dir": snapshot_dir},
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    "bad_dir",
    [
        "../outside",
        "..",
        "foo/../../outside",
        "/etc/impact",
        "C:/Windows/Temp/impact",
    ],
)
def test_config_rejects_path_traversal_dirs(tmp_path: Path, bad_dir: str) -> None:
    """snapshot_dir/report_dir from config.yaml must never escape the repo."""
    _write_config(tmp_path, bad_dir)
    with pytest.raises(ConfigNotFoundError) as exc_info:
        load_config(tmp_path)
    assert "snapshot_dir" in str(exc_info.value)


def test_config_accepts_normal_relative_dir(tmp_path: Path) -> None:
    _write_config(tmp_path, ".impact-agent/contracts")
    config = load_config(tmp_path)
    assert config.settings.snapshot_dir == ".impact-agent/contracts"
