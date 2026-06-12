"""Phase 3/4: end-to-end analyze scenario across a three-repo fixture ecosystem."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import git
import pytest
import yaml
from typer.testing import CliRunner

from impact_agent.cli import app

runner = CliRunner()

INVOICE_DTO_ID = "dto:Payments.Contracts.InvoiceDto"

INVOICE_CS = """\
namespace Payments.Contracts;

public class InvoiceDto
{
    public Guid Id { get; set; }
    public string BillTo { get; set; } = string.Empty;
    public decimal Amount { get; set; }
}
"""


def _make_provider(
    root: Path,
    linked: list[dict[str, Any]],
    fail_on: str = "breaking",
) -> git.Repo:
    """Create the PaymentService repo with a committed snapshot."""
    repo = git.Repo.init(root)
    repo.config_writer().set_value("user", "name", "Test").release()
    repo.config_writer().set_value("user", "email", "t@t.com").release()

    dto_dir = root / "src" / "Dtos"
    dto_dir.mkdir(parents=True)
    (dto_dir / "InvoiceDto.cs").write_text(INVOICE_CS, encoding="utf-8")

    (root / ".impact-agent").mkdir()
    (root / ".impact-agent" / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "project": {
                    "name": "PaymentService",
                    "language": "csharp",
                    "contract_sources": ["src/**/Dtos/**/*.cs"],
                },
                "linked_repos": linked,
                "consumes": [],
                "settings": {
                    "snapshot_dir": ".impact-agent/contracts",
                    "report_dir": ".impact-agent/reports",
                    "fail_on": fail_on,
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    repo.index.add(["src", ".impact-agent"])
    repo.index.commit("initial")
    return repo


def _write_consumer(root: Path, name: str, patterns: list[str], files: bool = False) -> None:
    """Create a consumer repo directory holding only a published snapshot."""
    contracts_dir = root / ".impact-agent" / "contracts"
    contracts_dir.mkdir(parents=True)
    contracts: dict[str, Any] = {}
    if files:
        contracts[INVOICE_DTO_ID] = {
            "id": INVOICE_DTO_ID,
            "kind": "dto",
            "file": "src/Mapping/InvoiceMap.cs",
        }
    lock = {
        "version": "2",
        "generated_at": "2026-01-01T00:00:00+00:00",
        "commit": "aaaaaaa",
        "tool_version": "0.1.0",
        "consumes": [{"from": "PaymentService", "contracts": patterns, "via": None}],
        "contracts": contracts,
    }
    (contracts_dir / "contracts.lock.json").write_text(
        json.dumps(lock, indent=2, sort_keys=True), encoding="utf-8"
    )


@pytest.fixture()
def ecosystem(tmp_path: Path) -> Path:
    """payment-service + invoice-service (exact consume) + reporting-service (glob)."""
    payment = tmp_path / "payment-service"
    payment.mkdir()
    _write_consumer(tmp_path / "invoice-service", "InvoiceService", [INVOICE_DTO_ID], files=True)
    _write_consumer(
        tmp_path / "reporting-service", "ReportingService", ["dto:Payments.Contracts.*"]
    )

    repo = _make_provider(
        payment,
        [
            {"name": "InvoiceService", "path": "../invoice-service"},
            {"name": "ReportingService", "path": "../reporting-service"},
        ],
    )

    # Commit the baseline snapshot
    import os

    cwd = os.getcwd()
    os.chdir(payment)
    try:
        result = runner.invoke(app, ["scan", "--full"])
        assert result.exit_code == 0, result.output
    finally:
        os.chdir(cwd)
    repo.index.add([".impact-agent/contracts"])
    repo.index.commit("chore: snapshot")
    return payment


def test_billto_payee_scenario(ecosystem: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Renaming BillTo -> Payee flags both consumers with HIGH risk and exits 2."""
    dto = ecosystem / "src" / "Dtos" / "InvoiceDto.cs"
    dto.write_text(dto.read_text(encoding="utf-8").replace("BillTo", "Payee"), encoding="utf-8")

    monkeypatch.chdir(ecosystem)
    result = runner.invoke(app, ["update"])
    assert result.exit_code == 2, result.output  # breaking rename

    result = runner.invoke(app, ["analyze"])
    assert result.exit_code == 2, result.output
    out = result.output
    assert "InvoiceService" in out
    assert "ReportingService" in out
    assert "HIGH" in out

    reports = list((ecosystem / ".impact-agent" / "reports").glob("impact-*.md"))
    assert len(reports) == 1
    report_text = reports[0].read_text(encoding="utf-8")
    assert "🔴 BREAKING" in report_text
    assert "InvoiceService" in report_text
    assert "src/Mapping/InvoiceMap.cs" in report_text  # consumer-declared file
    assert "ReportingService" in report_text


def test_analyze_no_changes_exits_clean(ecosystem: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ecosystem)
    result = runner.invoke(app, ["analyze"])
    assert result.exit_code == 0, result.output
    assert "No contract changes" in result.output


def test_analyze_changes_json_path(ecosystem: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """--changes-json drives analyze without any git baseline (CI flexibility)."""
    changes = [
        {
            "kind": "probable_rename",
            "severity": "breaking",
            "contract_id": INVOICE_DTO_ID,
            "detail": "InvoiceDto.BillTo probably renamed to Payee",
            "old": "BillTo",
            "new": "Payee",
        }
    ]
    changes_file = ecosystem / "changes.json"
    changes_file.write_text(json.dumps(changes), encoding="utf-8")

    monkeypatch.chdir(ecosystem)
    result = runner.invoke(app, ["analyze", "--changes-json", "changes.json", "--output", "-"])
    assert result.exit_code == 2, result.output
    assert "InvoiceService" in result.output
    assert "ReportingService" in result.output


def test_unconsumed_breaking_downgrades_to_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A breaking change nobody consumes prints a verify note; exit not breaking."""
    payment = tmp_path / "payment-service"
    payment.mkdir()
    _write_consumer(tmp_path / "invoice-service", "InvoiceService", ["dto:Other.Thing"])
    repo = _make_provider(
        payment,
        [{"name": "InvoiceService", "path": "../invoice-service"}],
        fail_on="warning",
    )
    monkeypatch.chdir(payment)
    result = runner.invoke(app, ["scan", "--full"])
    assert result.exit_code == 0, result.output
    repo.index.add([".impact-agent/contracts"])
    repo.index.commit("chore: snapshot")

    dto = payment / "src" / "Dtos" / "InvoiceDto.cs"
    dto.write_text(dto.read_text(encoding="utf-8").replace("BillTo", "Payee"), encoding="utf-8")
    runner.invoke(app, ["update"])  # refresh the snapshot; exit code covered elsewhere

    result = runner.invoke(app, ["analyze"])
    assert result.exit_code == 1, result.output  # warning, not breaking
    assert "no known consumers" in result.output


def test_missing_snapshot_listed_not_analyzed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payment = tmp_path / "payment-service"
    payment.mkdir()
    _write_consumer(tmp_path / "invoice-service", "InvoiceService", [INVOICE_DTO_ID])
    repo = _make_provider(
        payment,
        [
            {"name": "InvoiceService", "path": "../invoice-service"},
            {"name": "LegacyService", "path": "../legacy-service"},  # no snapshot
        ],
        fail_on="warning",
    )
    monkeypatch.chdir(payment)
    result = runner.invoke(app, ["scan", "--full"])
    assert result.exit_code == 0, result.output
    repo.index.add([".impact-agent/contracts"])
    repo.index.commit("chore: snapshot")

    dto = payment / "src" / "Dtos" / "InvoiceDto.cs"
    dto.write_text(dto.read_text(encoding="utf-8").replace("BillTo", "Payee"), encoding="utf-8")
    runner.invoke(app, ["update"])

    result = runner.invoke(app, ["analyze", "--output", "-"])
    assert "LegacyService" in result.output
    assert "Repos not analyzed" in result.output
    # breaking consumed by InvoiceService -> exit 2 even with the missing repo
    assert result.exit_code == 2, result.output
