"""Phase 2: Integration tests for gitio, update command, and hooks using real git repos."""

from __future__ import annotations

import shutil
from pathlib import Path

import git
import pytest
from typer.testing import CliRunner

from impact_agent.cli import app
from impact_agent.config import ProjectConfig, ProjectInfo, Settings
from impact_agent.gitio import NotAGitRepoError, StaleSnapshotError, changed_files, current_commit
from impact_agent.snapshot.scanner import scan_repo
from impact_agent.snapshot.writer import write_snapshot

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE_REPO = FIXTURES / "sample_repo"

runner = CliRunner()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_git_repo(path: Path) -> git.Repo:
    """Initialize a git repo with a first commit containing the sample_repo source."""
    repo = git.Repo.init(path)
    repo.config_writer().set_value("user", "name", "Test").release()
    repo.config_writer().set_value("user", "email", "test@test.com").release()

    src = path / "src"
    shutil.copytree(SAMPLE_REPO / "src", src)
    repo.index.add(["src"])
    repo.index.commit("initial: add source files")
    return repo


def _write_config_and_snapshot(repo_root: Path, repo: git.Repo) -> None:
    """Create .impact-agent/config.yaml and initial snapshot."""
    config = ProjectConfig(
        project=ProjectInfo(
            name="TestService",
            contract_sources=[
                "src/**/Dtos/**/*.cs",
                "src/**/Controllers/**/*.cs",
                "src/**/Events/**/*.cs",
            ],
        ),
        settings=Settings(snapshot_dir=".impact-agent/contracts"),
    )
    impact_dir = repo_root / ".impact-agent"
    impact_dir.mkdir(parents=True, exist_ok=True)

    import yaml
    (impact_dir / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "project": {
                    "name": config.project.name,
                    "language": "csharp",
                    "contract_sources": config.project.contract_sources,
                },
                "linked_repos": [],
                "consumes": [],
                "settings": config.settings.model_dump(),
            }
        ),
        encoding="utf-8",
    )

    contracts = scan_repo(repo_root, config)
    commit = repo.head.commit.hexsha[:7]
    write_snapshot(repo_root, config, contracts, commit)

    repo.index.add([".impact-agent"])
    repo.index.commit("chore: add initial snapshot")


# ---------------------------------------------------------------------------
# gitio tests
# ---------------------------------------------------------------------------


def test_current_commit(tmp_path: Path) -> None:
    _make_git_repo(tmp_path)
    sha = current_commit(tmp_path)
    assert sha is not None
    assert len(sha) == 7


def test_not_a_git_repo(tmp_path: Path) -> None:
    with pytest.raises(NotAGitRepoError):
        changed_files(tmp_path, "abc1234")


def test_stale_snapshot_error(tmp_path: Path) -> None:
    _make_git_repo(tmp_path)
    with pytest.raises(StaleSnapshotError):
        changed_files(tmp_path, "deadbeef")


def test_changed_files_rename(tmp_path: Path) -> None:
    repo = _make_git_repo(tmp_path)
    base_sha = repo.head.commit.hexsha[:7]

    # Rename a file and commit
    old = tmp_path / "src" / "Dtos" / "OrderDto.cs"
    new = tmp_path / "src" / "Dtos" / "OrderDtoV2.cs"
    old.rename(new)
    repo.index.remove(["src/Dtos/OrderDto.cs"])
    repo.index.add(["src/Dtos/OrderDtoV2.cs"])
    repo.index.commit("rename OrderDto.cs")

    result = changed_files(tmp_path, base_sha)
    assert "src/Dtos/OrderDto.cs" in result.renamed
    assert result.renamed["src/Dtos/OrderDto.cs"] == "src/Dtos/OrderDtoV2.cs"


# ---------------------------------------------------------------------------
# update command
# ---------------------------------------------------------------------------


def test_update_up_to_date(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_git_repo(tmp_path)
    _write_config_and_snapshot(tmp_path, repo)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["update"])
    assert result.exit_code == 0
    assert "up to date" in result.output.lower()


def test_update_rename_property(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rename BillTo → Payee produces PROBABLE_RENAME and exit 2."""
    repo = _make_git_repo(tmp_path)
    _write_config_and_snapshot(tmp_path, repo)

    # Mutate OrderDto: rename CustomerName → Purchaser
    dto_file = tmp_path / "src" / "Dtos" / "OrderDto.cs"
    content = dto_file.read_text(encoding="utf-8")
    dto_file.write_text(content.replace("CustomerName", "Purchaser"), encoding="utf-8")
    repo.index.add(["src/Dtos/OrderDto.cs"])
    repo.index.commit("rename CustomerName → Purchaser")

    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["update"])
    assert result.exit_code == 2  # breaking change
    out = result.output.lower()
    assert "probable_rename" in out or "purchaser" in out or "probably renamed" in out


def test_update_add_optional_property_exit_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_git_repo(tmp_path)
    _write_config_and_snapshot(tmp_path, repo)

    dto_file = tmp_path / "src" / "Dtos" / "ProductDto.cs"
    content = dto_file.read_text(encoding="utf-8")
    # Add an optional property
    new_props = "public string? Description { get; set; }\n    public decimal Price"
    dto_file.write_text(
        content.replace("public decimal Price", new_props),
        encoding="utf-8",
    )
    repo.index.add(["src/Dtos/ProductDto.cs"])
    repo.index.commit("add optional Description")

    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["update"])
    assert result.exit_code == 0  # info-only, no breaking


def test_update_delete_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_git_repo(tmp_path)
    _write_config_and_snapshot(tmp_path, repo)

    dto_file = tmp_path / "src" / "Dtos" / "ProductDto.cs"
    dto_file.unlink()
    repo.index.remove(["src/Dtos/ProductDto.cs"])
    repo.index.commit("delete ProductDto")

    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["update"])
    assert result.exit_code == 2
    assert "contract_removed" in result.output.lower() or "removed" in result.output.lower()


def test_update_file_move_no_contract_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Moving a file without content changes should not produce contract changes."""
    repo = _make_git_repo(tmp_path)
    _write_config_and_snapshot(tmp_path, repo)

    # Move file (content identical)
    old = tmp_path / "src" / "Dtos" / "ProductDto.cs"
    new_dir = tmp_path / "src" / "Dtos" / "Sub"
    new_dir.mkdir()
    new = new_dir / "ProductDto.cs"
    shutil.copy(old, new)
    old.unlink()
    repo.index.remove(["src/Dtos/ProductDto.cs"])
    repo.index.add(["src/Dtos/Sub/ProductDto.cs"])
    repo.index.commit("move ProductDto to Sub/")

    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["update"])
    # Content didn't change so no contract changes
    assert result.exit_code == 0


def test_update_no_snapshot_exits_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _make_git_repo(tmp_path)
    # Create config but no snapshot
    import yaml
    (tmp_path / ".impact-agent").mkdir()
    (tmp_path / ".impact-agent" / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "project": {"name": "X", "language": "csharp", "contract_sources": []},
                "linked_repos": [],
                "consumes": [],
                "settings": {
                    "snapshot_dir": ".impact-agent/contracts",
                    "report_dir": ".impact-agent/reports",
                    "fail_on": "breaking",
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["update"])
    assert result.exit_code == 2


# ---------------------------------------------------------------------------
# Hook install / uninstall
# ---------------------------------------------------------------------------


def test_install_hooks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    git.Repo.init(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["install-hooks"])
    assert result.exit_code == 0
    hook_file = tmp_path / ".git" / "hooks" / "pre-commit"
    assert hook_file.exists()
    content = hook_file.read_text(encoding="utf-8")
    assert "impact-agent" in content
    assert ">>> impact-agent >>>" in content


def test_install_hooks_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    git.Repo.init(tmp_path)
    monkeypatch.chdir(tmp_path)
    runner.invoke(app, ["install-hooks"])
    runner.invoke(app, ["install-hooks"])  # second install
    hook_file = tmp_path / ".git" / "hooks" / "pre-commit"
    content = hook_file.read_text(encoding="utf-8")
    assert content.count(">>> impact-agent >>>") == 1  # only one block


def test_uninstall_hooks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    git.Repo.init(tmp_path)
    monkeypatch.chdir(tmp_path)
    runner.invoke(app, ["install-hooks"])
    result = runner.invoke(app, ["uninstall-hooks"])
    assert result.exit_code == 0
    hook_file = tmp_path / ".git" / "hooks" / "pre-commit"
    content = hook_file.read_text(encoding="utf-8")
    assert "impact-agent" not in content


def test_uninstall_hooks_no_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    git.Repo.init(tmp_path)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["uninstall-hooks"])
    assert result.exit_code == 0
    assert "No impact-agent" in result.output
