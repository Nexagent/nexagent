"""Phase 6: drift gate, schema migrations, atomic writes, notifications, hardening."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from impact_agent.cli import app
from tests.test_phase3_analyze import INVOICE_DTO_ID, _make_provider, _write_consumer

runner = CliRunner()


# ---------------------------------------------------------------------------
# Drift gate (update --check)
# ---------------------------------------------------------------------------


def _provider_with_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    payment = tmp_path / "payment-service"
    payment.mkdir()
    repo = _make_provider(payment, [])
    monkeypatch.chdir(payment)
    assert runner.invoke(app, ["scan", "--full"]).exit_code == 0
    repo.index.add([".impact-agent/contracts"])
    repo.index.commit("chore: snapshot")
    return payment


def test_drift_check_clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _provider_with_snapshot(tmp_path, monkeypatch)
    result = runner.invoke(app, ["update", "--check"])
    assert result.exit_code == 0, result.output
    assert "up to date" in result.output.lower()


def test_drift_check_detects_stale_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payment = _provider_with_snapshot(tmp_path, monkeypatch)
    # Edit a DTO without running update
    dto = payment / "src" / "Dtos" / "InvoiceDto.cs"
    dto.write_text(dto.read_text(encoding="utf-8").replace("BillTo", "Payee"), encoding="utf-8")

    result = runner.invoke(app, ["update", "--check"])
    assert result.exit_code == 3, result.output
    assert "Snapshot out of date" in result.output
    assert "impact-agent update" in result.output
    # unified markdown diff shown
    assert "BillTo" in result.output or "Payee" in result.output


# ---------------------------------------------------------------------------
# Schema migrations
# ---------------------------------------------------------------------------


def test_migrate_v1_to_current() -> None:
    from impact_agent.schema.migrations import CURRENT_LOCK_VERSION, migrate_lock

    v1 = {"version": "1", "contracts": {"dto:X": {}}, "commit": "abc"}
    migrated = migrate_lock(v1)
    assert migrated["version"] == CURRENT_LOCK_VERSION
    assert migrated["consumes"] == []
    assert migrated["contracts"] == {"dto:X": {}}


def test_migrate_future_version_raises() -> None:
    from impact_agent.schema.migrations import UnsupportedSchemaError, migrate_lock

    with pytest.raises(UnsupportedSchemaError):
        migrate_lock({"version": "99"})


def test_read_lock_migrates_v1(tmp_path: Path) -> None:
    from impact_agent.config import ProjectConfig, ProjectInfo
    from impact_agent.snapshot.reader import read_lock

    config = ProjectConfig(project=ProjectInfo(name="X"))
    lock_dir = tmp_path / ".impact-agent" / "contracts"
    lock_dir.mkdir(parents=True)
    (lock_dir / "contracts.lock.json").write_text(
        json.dumps({"version": "1", "contracts": {}}), encoding="utf-8"
    )
    lock = read_lock(tmp_path, config)
    assert lock is not None
    assert lock["version"] == "2"


# ---------------------------------------------------------------------------
# Atomic writes + advisory lock
# ---------------------------------------------------------------------------


def test_snapshot_lock_blocks_concurrent_run(tmp_path: Path) -> None:
    from impact_agent.snapshot.writer import SnapshotLockedError, snapshot_lock

    with snapshot_lock(tmp_path):
        with pytest.raises(SnapshotLockedError):
            with snapshot_lock(tmp_path):
                pass
    # released after the context exits
    with snapshot_lock(tmp_path):
        pass


def test_stale_lock_is_broken(tmp_path: Path) -> None:
    import os

    from impact_agent.snapshot.writer import snapshot_lock

    lock_file = tmp_path / ".impact-agent" / ".lock"
    lock_file.parent.mkdir(parents=True)
    lock_file.write_text("12345", encoding="ascii")
    eleven_min_ago = __import__("time").time() - 660
    os.utime(lock_file, (eleven_min_ago, eleven_min_ago))

    with snapshot_lock(tmp_path):  # stale lock broken, no exception
        pass


def test_atomic_write_leaves_no_temp_files(tmp_path: Path) -> None:
    from impact_agent.config import ProjectConfig, ProjectInfo
    from impact_agent.snapshot.writer import write_snapshot

    config = ProjectConfig(project=ProjectInfo(name="X"))
    write_snapshot(tmp_path, config, [], "abc1234")
    snapshot_dir = tmp_path / ".impact-agent" / "contracts"
    leftovers = [p for p in snapshot_dir.iterdir() if ".tmp" in p.name]
    assert leftovers == []
    # written lock is valid JSON
    lock = json.loads((snapshot_dir / "contracts.lock.json").read_text(encoding="utf-8"))
    assert lock["version"] == "2"


# ---------------------------------------------------------------------------
# BOM / UTF-16 encodings
# ---------------------------------------------------------------------------

_PLAIN_DTO = """\
namespace Sample.Dtos;

public class BomDto
{
    public Guid Id { get; set; }
}
"""


@pytest.mark.parametrize(
    "encoded",
    [
        b"\xef\xbb\xbf" + _PLAIN_DTO.encode("utf-8"),  # UTF-8 BOM
        _PLAIN_DTO.encode("utf-16"),  # UTF-16 LE with BOM
        _PLAIN_DTO.encode("utf-16-be"),  # missing BOM variant via explicit BE + BOM below
    ],
)
def test_extractor_handles_bom_encodings(encoded: bytes) -> None:
    from impact_agent.extractor.csharp import CSharpExtractor

    if encoded.startswith(_PLAIN_DTO.encode("utf-16-be")[:2]):
        encoded = b"\xfe\xff" + encoded  # prepend BE BOM

    extractor = CSharpExtractor()
    contracts = extractor.extract_file(Path("."), "src/Dtos/BomDto.cs", encoded)
    assert len(contracts) == 1
    assert contracts[0].name == "BomDto"


# ---------------------------------------------------------------------------
# GitHub comment trimming
# ---------------------------------------------------------------------------


def test_trim_for_github_adds_marker_and_respects_limit() -> None:
    from impact_agent.analysis import _GITHUB_COMMENT_LIMIT, trim_for_github

    small = trim_for_github("# Report\nshort")
    assert small.startswith("<!-- impact-agent -->")

    big_transitive = (
        "# Report\nintro\n\n## Transitive impact (potential — verify)\n"
        + ("| repo | 2 | path |\n" * 4000)
        + "\n## Repos not analyzed\n| x | y |\n"
    )
    trimmed = trim_for_github(big_transitive)
    assert len(trimmed) <= _GITHUB_COMMENT_LIMIT
    assert "## Repos not analyzed" in trimmed  # later section preserved
    assert "Transitive impact table omitted" in trimmed


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------

REPORT_MD = """\
# Impact Report — PaymentService

Generated 2026-06-12 • baseline main@abc1234 • 1 change(s) analyzed • 2 repo(s) checked

## 🔴 BREAKING — InvoiceDto.BillTo probably renamed to Payee

| Consumer | Matched contract | Risk | Files | Suggested action |
|---|---|---|---|---|
| InvoiceService | `dto:Payments.Contracts.InvoiceDto` | HIGH | — | Update mapping |
| ReportingService | `dto:Payments.Contracts.InvoiceDto` | MEDIUM | — | Update binding |

## Repos not analyzed

| Repo | Reason |
|---|---|
"""


def test_parse_report_sections_extracts_high_consumers() -> None:
    from impact_agent.notify import parse_report_sections

    sections = parse_report_sections(REPORT_MD)
    assert len(sections) == 1
    assert sections[0].title == "InvoiceDto.BillTo probably renamed to Payee"
    assert sections[0].consumers == ["InvoiceService"]  # MEDIUM rows excluded


def test_marker_hash_is_stable() -> None:
    from impact_agent.notify import marker_hash

    a = marker_hash("abc1234", "Title")
    assert a == marker_hash("abc1234", "Title")
    assert a != marker_hash("abc1235", "Title")


def test_notify_dry_run_prints_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import yaml

    payment = tmp_path / "payment-service"
    payment.mkdir()
    repo = _make_provider(payment, [])
    config_file = payment / ".impact-agent" / "config.yaml"
    config = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    config["linked_repos"] = [
        {
            "name": "InvoiceService",
            "path": "../invoice-service",
            "remote": "https://github.com/org/invoice-service",
        }
    ]
    config["notifications"] = {
        "on": "merge_breaking",
        "channels": [{"type": "github_issue", "labels": ["impact-agent"]}],
    }
    config_file.write_text(yaml.safe_dump(config), encoding="utf-8")
    monkeypatch.chdir(payment)
    assert runner.invoke(app, ["scan", "--full"]).exit_code == 0
    repo.index.add([".impact-agent"])
    repo.index.commit("snapshot")

    report = payment / "report.md"
    report.write_text(REPORT_MD, encoding="utf-8")

    result = runner.invoke(app, ["notify", "--report", "report.md", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "[dry-run]" in result.output
    assert "org/invoice-service" in result.output
    assert "[impact-agent] Breaking change in PaymentService" in result.output


def test_notify_idempotent_updates_existing_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second notify run PATCHes the existing issue instead of opening a duplicate."""
    import impact_agent.notify as notify_mod
    from impact_agent.config import (
        LinkedRepo,
        NotificationChannel,
        NotificationsConfig,
        ProjectConfig,
        ProjectInfo,
    )

    api_calls: list[tuple[str, str]] = []
    issue_store: list[dict[str, Any]] = []

    def fake_api(method: str, url: str, token: str, payload: Any = None) -> Any:
        api_calls.append((method, url))
        if method == "GET":
            return issue_store
        if method == "POST":
            issue = {"number": len(issue_store) + 1, "body": payload["body"]}
            issue_store.append(issue)
            return issue
        if method == "PATCH":
            return {"number": 1}
        raise AssertionError(method)

    monkeypatch.setattr(notify_mod, "_api_request", fake_api)
    monkeypatch.setenv("IMPACT_AGENT_GIT_TOKEN", "test-token")

    config = ProjectConfig(
        project=ProjectInfo(name="PaymentService"),
        linked_repos=[
            LinkedRepo(
                name="InvoiceService",
                path="../invoice-service",
                remote="https://github.com/org/invoice-service",
            )
        ],
        notifications=NotificationsConfig(
            channels=[NotificationChannel(type="github_issue", labels=["impact-agent"])]
        ),
    )

    report = tmp_path / "report.md"
    report.write_text(REPORT_MD, encoding="utf-8")

    code = notify_mod.run_notify(tmp_path, config, report, dry_run=False)
    assert code == 0
    assert ("POST", f"{notify_mod._API_BASE}/repos/org/invoice-service/issues") in api_calls

    # Second run: GET finds the marker in the stored body -> PATCH, no second POST
    api_calls.clear()
    code = notify_mod.run_notify(tmp_path, config, report, dry_run=False)
    assert code == 0
    posts = [c for c in api_calls if c[0] == "POST"]
    patches = [c for c in api_calls if c[0] == "PATCH"]
    assert posts == []
    assert len(patches) == 1


def test_notify_requires_token_for_github(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from impact_agent.config import (
        LinkedRepo,
        NotificationChannel,
        NotificationsConfig,
        ProjectConfig,
        ProjectInfo,
    )
    from impact_agent.notify import run_notify

    monkeypatch.delenv("IMPACT_AGENT_GIT_TOKEN", raising=False)
    config = ProjectConfig(
        project=ProjectInfo(name="PaymentService"),
        linked_repos=[LinkedRepo(name="InvoiceService", path="../x")],
        notifications=NotificationsConfig(
            channels=[NotificationChannel(type="github_issue")]
        ),
    )
    report = tmp_path / "report.md"
    report.write_text(REPORT_MD, encoding="utf-8")
    assert run_notify(tmp_path, config, report, dry_run=False) == 4


# ---------------------------------------------------------------------------
# Exit-code contract
# ---------------------------------------------------------------------------


def test_exit_code_contract_clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _provider_with_snapshot(tmp_path, monkeypatch)
    assert runner.invoke(app, ["analyze"]).exit_code == 0  # 0 = clean


def test_exit_code_contract_breaking(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payment = tmp_path / "payment-service"
    payment.mkdir()
    _write_consumer(tmp_path / "invoice-service", "InvoiceService", [INVOICE_DTO_ID])
    repo = _make_provider(payment, [{"name": "InvoiceService", "path": "../invoice-service"}])
    monkeypatch.chdir(payment)
    assert runner.invoke(app, ["scan", "--full"]).exit_code == 0
    repo.index.add([".impact-agent/contracts"])
    repo.index.commit("snapshot")
    dto = payment / "src" / "Dtos" / "InvoiceDto.cs"
    dto.write_text(dto.read_text(encoding="utf-8").replace("BillTo", "Payee"), encoding="utf-8")
    runner.invoke(app, ["update"])
    assert runner.invoke(app, ["analyze"]).exit_code == 2  # 2 = breaking


def test_exit_code_contract_drift_is_3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payment = _provider_with_snapshot(tmp_path, monkeypatch)
    dto = payment / "src" / "Dtos" / "InvoiceDto.cs"
    dto.write_text(dto.read_text(encoding="utf-8").replace("Amount", "Total"), encoding="utf-8")
    assert runner.invoke(app, ["update", "--check"]).exit_code == 3  # 3 = drift


def test_drift_check_ignores_comment_only_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payment = _provider_with_snapshot(tmp_path, monkeypatch)
    dto = payment / "src" / "Dtos" / "InvoiceDto.cs"
    dto.write_text(dto.read_text(encoding="utf-8") + "\n// comment only\n", encoding="utf-8")
    assert runner.invoke(app, ["update", "--check"]).exit_code == 0


def test_exit_code_contract_config_error_is_4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["analyze"]).exit_code == 4  # 4 = config/usage error
    assert runner.invoke(app, ["ci"]).exit_code == 4


def test_ci_command_drift_then_analyze(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payment = _provider_with_snapshot(tmp_path, monkeypatch)
    result = runner.invoke(app, ["ci", "--output", "ci-report.md"])
    # clean repo, no changes -> 0 and no drift
    assert result.exit_code == 0, result.output

    # stale snapshot -> 3 before any analysis
    dto = payment / "src" / "Dtos" / "InvoiceDto.cs"
    dto.write_text(dto.read_text(encoding="utf-8").replace("BillTo", "Payee"), encoding="utf-8")
    assert runner.invoke(app, ["ci"]).exit_code == 3
