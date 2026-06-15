"""Phase 1 tests: config, scanner, writer, and CLI commands."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from impact_agent.cli import app
from impact_agent.config import (
    ConfigNotFoundError,
    ProjectConfig,
    ProjectInfo,
    Settings,
    load_config,
)
from impact_agent.snapshot.scanner import DuplicateContractError, scan_repo
from impact_agent.snapshot.writer import write_snapshot

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE_REPO = FIXTURES / "sample_repo"
GOLDEN = FIXTURES / "golden"

runner = CliRunner()


# ---------------------------------------------------------------------------
# Config loader
# ---------------------------------------------------------------------------


def test_load_config_missing(tmp_path: Path) -> None:
    with pytest.raises(ConfigNotFoundError, match="impact-agent init"):
        load_config(tmp_path)


def test_load_config_valid(tmp_path: Path) -> None:
    (tmp_path / ".impact-agent").mkdir()
    (tmp_path / ".impact-agent" / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "project": {
                    "name": "TestProject",
                    "language": "csharp",
                    "contract_sources": ["src/**/*.cs"],
                },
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
    config = load_config(tmp_path)
    assert config.project.name == "TestProject"
    assert config.project.contract_sources == ["src/**/*.cs"]


def test_load_config_validation_error(tmp_path: Path) -> None:
    (tmp_path / ".impact-agent").mkdir()
    (tmp_path / ".impact-agent" / "config.yaml").write_text(
        yaml.safe_dump({"project": {"name": "X", "language": "csharp", "contract_sources": "bad"}}),
        encoding="utf-8",
    )
    with pytest.raises(ConfigNotFoundError, match="contract_sources"):
        load_config(tmp_path)


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------


def _make_config(sources: list[str]) -> ProjectConfig:
    return ProjectConfig(
        project=ProjectInfo(name="SampleService", contract_sources=sources)
    )


def test_scanner_finds_contracts() -> None:
    config = _make_config(
        [
            "src/**/Dtos/**/*.cs",
            "src/**/Controllers/**/*.cs",
            "src/**/Events/**/*.cs",
        ]
    )
    contracts = scan_repo(SAMPLE_REPO, config)
    ids = {c.id for c in contracts}
    assert "dto:Sample.Dtos.OrderDto" in ids
    assert "dto:Sample.Dtos.ProductDto" in ids
    assert "endpoint:GET:/api/v1/orders/{id}" in ids
    assert "endpoint:POST:/api/v1/orders" in ids
    assert "event:Sample.Events.OrderCreatedEvent" in ids


def test_scanner_ignores_decoy() -> None:
    # Internal/HelperService.cs is NOT in the globs, should be absent
    config = _make_config(
        [
            "src/**/Dtos/**/*.cs",
            "src/**/Controllers/**/*.cs",
            "src/**/Events/**/*.cs",
        ]
    )
    contracts = scan_repo(SAMPLE_REPO, config)
    names = {c.name for c in contracts}
    assert "HelperService" not in names


def test_scanner_duplicate_raises(tmp_path: Path) -> None:
    # Create two files defining the same class
    src = tmp_path / "src" / "Dtos"
    src.mkdir(parents=True)
    cs = "namespace Sample.Dtos;\npublic class OrderDto { public Guid Id { get; set; } }\n"
    (src / "OrderDto.cs").write_text(cs, encoding="utf-8")
    (src / "OrderDto2.cs").write_text(cs, encoding="utf-8")

    config = _make_config(["src/**/Dtos/**/*.cs"])
    with pytest.raises(DuplicateContractError, match="dto:Sample.Dtos.OrderDto"):
        scan_repo(tmp_path, config)


def test_scanner_skips_bin(tmp_path: Path) -> None:
    # Put a CS file inside bin/ — should be skipped
    (tmp_path / "bin" / "Dtos").mkdir(parents=True)
    cs = "namespace Sample.Dtos;\npublic class OrderDto { public Guid Id { get; set; } }\n"
    (tmp_path / "bin" / "Dtos" / "OrderDto.cs").write_text(cs, encoding="utf-8")

    config = _make_config(["bin/**/Dtos/**/*.cs"])
    contracts = scan_repo(tmp_path, config)
    assert contracts == []


# ---------------------------------------------------------------------------
# Writer — golden file comparison
# ---------------------------------------------------------------------------


def _normalize(text: str) -> str:
    """Normalize line endings for cross-platform comparison."""
    return text.replace("\r\n", "\n")


def test_writer_lock_matches_golden(tmp_path: Path) -> None:
    config = ProjectConfig(
        project=ProjectInfo(
            name="SampleService",
            contract_sources=[
                "src/**/Dtos/**/*.cs",
                "src/**/Controllers/**/*.cs",
                "src/**/Events/**/*.cs",
            ],
        ),
        settings=Settings(snapshot_dir=".impact-agent/contracts"),
    )
    contracts = scan_repo(SAMPLE_REPO, config)
    paths = write_snapshot(
        tmp_path,
        config,
        contracts,
        "abc1234",
        generated_at="2026-01-01T00:00:00+00:00",
    )

    actual = json.loads(paths.lock.read_text(encoding="utf-8"))
    expected = json.loads((GOLDEN / "contracts.lock.json").read_text(encoding="utf-8"))
    assert actual == expected


def test_writer_markdown_matches_golden(tmp_path: Path) -> None:
    config = ProjectConfig(
        project=ProjectInfo(
            name="SampleService",
            contract_sources=[
                "src/**/Dtos/**/*.cs",
                "src/**/Controllers/**/*.cs",
                "src/**/Events/**/*.cs",
            ],
        ),
        settings=Settings(snapshot_dir=".impact-agent/contracts"),
    )
    contracts = scan_repo(SAMPLE_REPO, config)
    paths = write_snapshot(
        tmp_path,
        config,
        contracts,
        "abc1234",
        generated_at="2026-01-01T00:00:00+00:00",
    )

    actual = _normalize(paths.markdown.read_text(encoding="utf-8"))
    expected = _normalize((GOLDEN / "api-contracts.md").read_text(encoding="utf-8"))
    assert actual == expected


def test_writer_deterministic(tmp_path: Path) -> None:
    """Two runs with identical inputs produce byte-identical output."""
    config = ProjectConfig(
        project=ProjectInfo(
            name="SampleService",
            contract_sources=[
                "src/**/Dtos/**/*.cs",
                "src/**/Controllers/**/*.cs",
                "src/**/Events/**/*.cs",
            ],
        ),
        settings=Settings(snapshot_dir=".impact-agent/contracts"),
    )
    contracts = scan_repo(SAMPLE_REPO, config)

    dir1 = tmp_path / "run1"
    dir2 = tmp_path / "run2"

    ts = "2026-01-01T00:00:00+00:00"
    p1 = write_snapshot(dir1, config, contracts, "abc1234", generated_at=ts)
    p2 = write_snapshot(dir2, config, contracts, "abc1234", generated_at=ts)

    assert p1.lock.read_bytes() == p2.lock.read_bytes()
    assert p1.markdown.read_bytes() == p2.markdown.read_bytes()


# ---------------------------------------------------------------------------
# CLI — init command
# ---------------------------------------------------------------------------


def test_cli_init_creates_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        app,
        [
            "init",
            "--name", "TestProject",
            "--sources", "src/**/*.cs",
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    config_path = tmp_path / ".impact-agent" / "config.yaml"
    assert config_path.exists()
    config = load_config(tmp_path)
    assert config.project.name == "TestProject"
    assert config.project.contract_sources == ["src/**/*.cs"]


def test_cli_init_creates_directories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    runner.invoke(app, ["init", "--name", "X", "--sources", "src/**/*.cs", "--yes"])
    assert (tmp_path / ".impact-agent" / "contracts").is_dir()
    assert (tmp_path / ".impact-agent" / "reports").is_dir()


def test_cli_init_updates_gitignore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    runner.invoke(app, ["init", "--name", "X", "--sources", "src/**/*.cs", "--yes"])
    gitignore = (tmp_path / ".gitignore").read_text(encoding="utf-8")
    assert ".impact-agent/reports/" in gitignore


def test_cli_init_idempotent_without_force(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    runner.invoke(app, ["init", "--name", "X", "--sources", "src/**/*.cs", "--yes"])
    result = runner.invoke(app, ["init", "--name", "X", "--sources", "src/**/*.cs", "--yes"])
    assert result.exit_code == 1
    combined = result.output.lower() + (result.stderr or "").lower()
    assert "already exists" in combined


def test_cli_init_force_overwrites(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    runner.invoke(app, ["init", "--name", "First", "--sources", "src/**/*.cs", "--yes"])
    result = runner.invoke(
        app, ["init", "--name", "Second", "--sources", "src/**/*.cs", "--yes", "--force"]
    )
    assert result.exit_code == 0
    config = load_config(tmp_path)
    assert config.project.name == "Second"


def test_cli_init_with_linked_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    linked_path = tmp_path / "other-service"
    linked_path.mkdir()
    result = runner.invoke(
        app,
        [
            "init",
            "--name", "MyService",
            "--sources", "src/**/*.cs",
            "--link", f"OtherService:{linked_path}",
            "--yes",
        ],
    )
    assert result.exit_code == 0
    config = load_config(tmp_path)
    assert len(config.linked_repos) == 1
    assert config.linked_repos[0].name == "OtherService"


# ---------------------------------------------------------------------------
# CLI — scan --full command
# ---------------------------------------------------------------------------


def test_cli_scan_full(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Set up a mini repo: copy sample_repo into tmp and create config
    src_dir = tmp_path / "src"
    shutil.copytree(SAMPLE_REPO / "src", src_dir)
    monkeypatch.chdir(tmp_path)

    runner.invoke(
        app,
        [
            "init",
            "--name", "SampleService",
            "--sources", "src/**/Dtos/**/*.cs,src/**/Controllers/**/*.cs,src/**/Events/**/*.cs",
            "--yes",
        ],
    )

    result = runner.invoke(app, ["scan", "--full"])
    assert result.exit_code == 0
    assert (tmp_path / ".impact-agent" / "contracts" / "contracts.lock.json").exists()
    assert (tmp_path / ".impact-agent" / "contracts" / "api-contracts.md").exists()


def test_cli_scan_full_without_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["scan", "--full"])
    assert result.exit_code == 1
