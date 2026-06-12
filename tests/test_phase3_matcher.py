"""Phase 3: pure unit tests for the impact matcher and naive risk mapping."""

from __future__ import annotations

from typing import Any

from impact_agent.config import LinkedRepo
from impact_agent.diff.engine import Change, ChangeKind, Severity
from impact_agent.linker.matcher import match_impacts


def _change(
    contract_id: str = "dto:Payments.Contracts.Invoice",
    kind: ChangeKind = ChangeKind.PROBABLE_RENAME,
    severity: Severity = Severity.BREAKING,
    new: str | None = None,
) -> Change:
    return Change(
        kind=kind,
        severity=severity,
        contract_id=contract_id,
        detail="Invoice.BillTo probably renamed to Payee",
        old="BillTo",
        new=new or "Payee",
    )


def _consumer_lock(
    patterns: list[str],
    from_repo: str = "PaymentService",
    via: str | None = None,
    contracts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "version": "2",
        "consumes": [{"from": from_repo, "contracts": patterns, "via": via}],
        "contracts": contracts or {},
    }


def _repo(name: str = "InvoiceService") -> LinkedRepo:
    return LinkedRepo(name=name, path=f"../{name.lower()}")


def test_exact_match() -> None:
    change = _change()
    lock = _consumer_lock(["dto:Payments.Contracts.Invoice"])
    impacts = match_impacts([change], [(_repo(), lock)], "PaymentService")
    assert len(impacts) == 1
    assert impacts[0].repo == "InvoiceService"
    assert impacts[0].consumed_id == "dto:Payments.Contracts.Invoice"
    assert impacts[0].matched_by == "dto:Payments.Contracts.Invoice"
    assert impacts[0].risk == "HIGH"  # naive: breaking -> HIGH


def test_glob_match() -> None:
    change = _change()
    lock = _consumer_lock(["dto:Payments.Contracts.*"])
    impacts = match_impacts([change], [(_repo(), lock)], "PaymentService")
    assert len(impacts) == 1
    assert impacts[0].matched_by == "dto:Payments.Contracts.*"


def test_from_repo_filter_excludes_other_providers() -> None:
    change = _change()
    lock = _consumer_lock(["dto:Payments.Contracts.*"], from_repo="SomeOtherService")
    impacts = match_impacts([change], [(_repo(), lock)], "PaymentService")
    assert impacts == []


def test_from_wildcard_matches_any_provider() -> None:
    change = _change()
    lock = _consumer_lock(["dto:Payments.Contracts.*"], from_repo="*")
    impacts = match_impacts([change], [(_repo(), lock)], "PaymentService")
    assert len(impacts) == 1


def test_consumer_files_filled_when_consumer_redeclares_contract() -> None:
    change = _change()
    lock = _consumer_lock(
        ["dto:Payments.Contracts.Invoice"],
        contracts={
            "dto:Payments.Contracts.Invoice": {"file": "src/Mapping/InvoiceMap.cs"}
        },
    )
    impacts = match_impacts([change], [(_repo(), lock)], "PaymentService")
    assert impacts[0].consumer_files == ["src/Mapping/InvoiceMap.cs"]


def test_consumer_files_empty_when_not_redeclared() -> None:
    change = _change()
    lock = _consumer_lock(["dto:Payments.Contracts.Invoice"])
    impacts = match_impacts([change], [(_repo(), lock)], "PaymentService")
    assert impacts[0].consumer_files == []


def test_no_match_for_unconsumed_contract() -> None:
    change = _change(contract_id="dto:Payments.Contracts.Receipt")
    lock = _consumer_lock(["dto:Payments.Contracts.Invoice"])
    impacts = match_impacts([change], [(_repo(), lock)], "PaymentService")
    assert impacts == []


def test_contract_level_rename_matches_new_id_too() -> None:
    change = _change(
        contract_id="dto:Payments.Contracts.Invoice",
        new="dto:Payments.Contracts.InvoiceV2",
    )
    lock = _consumer_lock(["dto:Payments.Contracts.InvoiceV2"])
    impacts = match_impacts([change], [(_repo(), lock)], "PaymentService")
    assert len(impacts) == 1
    assert impacts[0].consumed_id == "dto:Payments.Contracts.InvoiceV2"


def test_warning_severity_maps_to_medium() -> None:
    change = _change(kind=ChangeKind.RESPONSE_TYPE_CHANGED, severity=Severity.WARNING)
    lock = _consumer_lock(["dto:Payments.Contracts.*"])
    impacts = match_impacts([change], [(_repo(), lock)], "PaymentService")
    assert impacts[0].risk == "MEDIUM"


def test_multiple_consumers_sorted_output() -> None:
    change = _change()
    lock_a = _consumer_lock(["dto:Payments.Contracts.*"])
    lock_b = _consumer_lock(["dto:Payments.Contracts.Invoice"])
    impacts = match_impacts(
        [change],
        [(_repo("ReportingService"), lock_a), (_repo("InvoiceService"), lock_b)],
        "PaymentService",
    )
    assert [i.repo for i in impacts] == ["InvoiceService", "ReportingService"]
