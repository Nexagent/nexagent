"""Phase 2: Pure unit tests for the diff engine."""

from __future__ import annotations

from impact_agent.diff.engine import ChangeKind, Severity, diff
from impact_agent.models import Contract, ContractKind, EndpointDef, PropertyDef


def _dto(
    contract_id: str, name: str, props: list[PropertyDef], file: str = "src/Dtos/Foo.cs"
) -> Contract:
    return Contract(
        kind=ContractKind.DTO,
        id=contract_id,
        name=name,
        namespace="NS",
        file=file,
        properties=props,
    )


def _prop(
    name: str, type: str = "string", nullable: bool = False, required: bool = True
) -> PropertyDef:
    return PropertyDef(name=name, type=type, nullable=nullable, required=required)


def _endpoint(
    contract_id: str,
    verb: str,
    route: str,
    request_type: str | None = None,
    response_types: dict[int, str] | None = None,
    file: str = "src/Controllers/Foo.cs",
) -> Contract:
    ep = EndpointDef(
        verb=verb,
        route=route,
        request_type=request_type,
        response_types=response_types or {200: "FooDto"},
    )
    return Contract(
        kind=ContractKind.ENDPOINT,
        id=contract_id,
        name=f"NS.FooController.{verb.capitalize()}",
        namespace="NS",
        file=file,
        endpoint=ep,
    )


# ---------------------------------------------------------------------------
# Added / removed contracts
# ---------------------------------------------------------------------------


def test_contract_added() -> None:
    old: dict[str, Contract] = {}
    new = {"dto:NS.Foo": _dto("dto:NS.Foo", "Foo", [_prop("Id", "Guid")])}
    changes = diff(old, new)
    assert len(changes) == 1
    assert changes[0].kind == ChangeKind.CONTRACT_ADDED
    assert changes[0].severity == Severity.INFO


def test_contract_removed() -> None:
    old = {"dto:NS.Foo": _dto("dto:NS.Foo", "Foo", [_prop("Id", "Guid")])}
    new: dict[str, Contract] = {}
    changes = diff(old, new)
    assert len(changes) == 1
    assert changes[0].kind == ChangeKind.CONTRACT_REMOVED
    assert changes[0].severity == Severity.BREAKING


# ---------------------------------------------------------------------------
# Property changes
# ---------------------------------------------------------------------------


def test_property_rename_single_candidate() -> None:
    """BillTo → Payee with identical type: exactly one PROBABLE_RENAME."""
    old_c = _dto("dto:NS.Invoice", "Invoice", [_prop("Id", "Guid"), _prop("BillTo", "string")])
    new_c = _dto("dto:NS.Invoice", "Invoice", [_prop("Id", "Guid"), _prop("Payee", "string")])
    changes = diff({"dto:NS.Invoice": old_c}, {"dto:NS.Invoice": new_c})
    rename_changes = [c for c in changes if c.kind == ChangeKind.PROBABLE_RENAME]
    assert len(rename_changes) == 1
    assert rename_changes[0].old == "BillTo"
    assert rename_changes[0].new == "Payee"
    # No add or remove for the renamed pair
    assert not any(c.kind == ChangeKind.PROPERTY_REMOVED for c in changes)
    added_kinds = (ChangeKind.PROPERTY_ADDED_OPTIONAL, ChangeKind.PROPERTY_ADDED_REQUIRED)
    assert not any(c.kind in added_kinds for c in changes)


def test_property_rename_ambiguous() -> None:
    """Two removed props with same signature → falls back to remove + add, no rename."""
    old_c = _dto(
        "dto:NS.Inv",
        "Inv",
        [_prop("BillTo", "string"), _prop("ShipTo", "string"), _prop("Id", "Guid")],
    )
    new_c = _dto(
        "dto:NS.Inv",
        "Inv",
        [_prop("Payee", "string"), _prop("Recipient", "string"), _prop("Id", "Guid")],
    )
    changes = diff({"dto:NS.Inv": old_c}, {"dto:NS.Inv": new_c})
    assert not any(c.kind == ChangeKind.PROBABLE_RENAME for c in changes)
    removed = [c for c in changes if c.kind == ChangeKind.PROPERTY_REMOVED]
    assert len(removed) == 2


def test_property_type_changed() -> None:
    old_c = _dto("dto:NS.Foo", "Foo", [_prop("Amount", "int")])
    new_c = _dto("dto:NS.Foo", "Foo", [_prop("Amount", "decimal")])
    changes = diff({"dto:NS.Foo": old_c}, {"dto:NS.Foo": new_c})
    assert any(c.kind == ChangeKind.PROPERTY_TYPE_CHANGED for c in changes)
    tc = next(c for c in changes if c.kind == ChangeKind.PROPERTY_TYPE_CHANGED)
    assert tc.old == "int"
    assert tc.new == "decimal"
    assert tc.severity == Severity.BREAKING


def test_property_added_optional() -> None:
    old_c = _dto("dto:NS.Foo", "Foo", [_prop("Id", "Guid")])
    new_c = _dto(
        "dto:NS.Foo",
        "Foo",
        [_prop("Id", "Guid"), _prop("Notes", "string", nullable=True, required=False)],
    )
    changes = diff({"dto:NS.Foo": old_c}, {"dto:NS.Foo": new_c})
    assert any(c.kind == ChangeKind.PROPERTY_ADDED_OPTIONAL for c in changes)
    assert changes[0].severity == Severity.INFO


def test_property_added_required() -> None:
    old_c = _dto("dto:NS.Foo", "Foo", [_prop("Id", "Guid")])
    new_c = _dto("dto:NS.Foo", "Foo", [_prop("Id", "Guid"), _prop("Name", "string", required=True)])
    changes = diff({"dto:NS.Foo": old_c}, {"dto:NS.Foo": new_c})
    assert any(c.kind == ChangeKind.PROPERTY_ADDED_REQUIRED for c in changes)
    assert changes[0].severity == Severity.BREAKING


def test_nullability_tightened() -> None:
    old_c = _dto("dto:NS.Foo", "Foo", [_prop("Name", "string", nullable=True, required=False)])
    new_c = _dto("dto:NS.Foo", "Foo", [_prop("Name", "string", nullable=False, required=True)])
    changes = diff({"dto:NS.Foo": old_c}, {"dto:NS.Foo": new_c})
    assert any(c.kind == ChangeKind.PROPERTY_NULLABILITY_TIGHTENED for c in changes)
    assert changes[0].severity == Severity.BREAKING


def test_nullability_relaxed() -> None:
    old_c = _dto("dto:NS.Foo", "Foo", [_prop("Name", "string", nullable=False, required=True)])
    new_c = _dto("dto:NS.Foo", "Foo", [_prop("Name", "string", nullable=True, required=False)])
    changes = diff({"dto:NS.Foo": old_c}, {"dto:NS.Foo": new_c})
    assert any(c.kind == ChangeKind.PROPERTY_NULLABILITY_RELAXED for c in changes)
    assert changes[0].severity == Severity.INFO


# ---------------------------------------------------------------------------
# File move — same content_hash → no changes
# ---------------------------------------------------------------------------


def test_file_move_no_changes() -> None:
    c = _dto("dto:NS.Foo", "Foo", [_prop("Id", "Guid")], file="src/Dtos/Foo.cs")
    c_moved = _dto("dto:NS.Foo", "Foo", [_prop("Id", "Guid")], file="src/Other/Foo.cs")
    # Same content_hash because properties are identical
    assert c.content_hash == c_moved.content_hash
    changes = diff({"dto:NS.Foo": c}, {"dto:NS.Foo": c_moved})
    assert changes == []


# ---------------------------------------------------------------------------
# Endpoint changes
# ---------------------------------------------------------------------------


def test_endpoint_route_changed() -> None:
    old_ep = _endpoint("endpoint:GET:/api/v1/orders", "GET", "/api/v1/orders")
    new_ep = _endpoint("endpoint:GET:/api/v1/orders", "GET", "/api/v2/orders")
    changes = diff({"endpoint:GET:/api/v1/orders": old_ep}, {"endpoint:GET:/api/v1/orders": new_ep})
    assert any(c.kind == ChangeKind.ENDPOINT_ROUTE_CHANGED for c in changes)


def test_endpoint_removed() -> None:
    ep = _endpoint("endpoint:DELETE:/api/v1/items/{id}", "DELETE", "/api/v1/items/{id}")
    changes = diff({"endpoint:DELETE:/api/v1/items/{id}": ep}, {})
    assert any(c.kind == ChangeKind.CONTRACT_REMOVED for c in changes)


def test_response_type_changed() -> None:
    old_ep = _endpoint("endpoint:GET:/api/foo", "GET", "/api/foo", response_types={200: "FooDto"})
    new_ep = _endpoint("endpoint:GET:/api/foo", "GET", "/api/foo", response_types={200: "BarDto"})
    changes = diff({"endpoint:GET:/api/foo": old_ep}, {"endpoint:GET:/api/foo": new_ep})
    assert any(c.kind == ChangeKind.RESPONSE_TYPE_CHANGED for c in changes)
    assert changes[0].severity == Severity.WARNING


# ---------------------------------------------------------------------------
# Contract-level rename
# ---------------------------------------------------------------------------


def test_contract_level_rename() -> None:
    old_c = _dto("dto:NS.Invoice", "Invoice", [_prop("Id", "Guid"), _prop("Total", "decimal")])
    new_c = _dto("dto:NS.Bill", "Bill", [_prop("Id", "Guid"), _prop("Total", "decimal")])
    changes = diff({"dto:NS.Invoice": old_c}, {"dto:NS.Bill": new_c})
    renames = [c for c in changes if c.kind == ChangeKind.PROBABLE_RENAME]
    assert len(renames) == 1
    assert renames[0].old == "dto:NS.Invoice"
    assert renames[0].new == "dto:NS.Bill"
