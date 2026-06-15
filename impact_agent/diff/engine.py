"""Pure diff engine: classify contract changes between two snapshots."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel

from impact_agent.models import Contract, ContractKind, PropertyDef


class ChangeKind(StrEnum):
    CONTRACT_ADDED = "contract_added"
    CONTRACT_REMOVED = "contract_removed"
    PROPERTY_ADDED_OPTIONAL = "prop_added_opt"
    PROPERTY_ADDED_REQUIRED = "prop_added_req"
    PROPERTY_REMOVED = "prop_removed"
    PROPERTY_TYPE_CHANGED = "prop_type_changed"
    PROPERTY_NULLABILITY_TIGHTENED = "prop_nullability_tightened"
    PROPERTY_NULLABILITY_RELAXED = "prop_nullability_relaxed"
    PROBABLE_RENAME = "probable_rename"
    ENDPOINT_ROUTE_CHANGED = "endpoint_route"
    ENDPOINT_REMOVED = "endpoint_removed"
    REQUEST_TYPE_CHANGED = "request_type"
    RESPONSE_TYPE_CHANGED = "response_type"


class Severity(StrEnum):
    BREAKING = "breaking"
    WARNING = "warning"
    INFO = "info"


_KIND_SEVERITY: dict[ChangeKind, Severity] = {
    ChangeKind.CONTRACT_ADDED: Severity.INFO,
    ChangeKind.CONTRACT_REMOVED: Severity.BREAKING,
    ChangeKind.PROPERTY_ADDED_OPTIONAL: Severity.INFO,
    ChangeKind.PROPERTY_ADDED_REQUIRED: Severity.BREAKING,
    ChangeKind.PROPERTY_REMOVED: Severity.BREAKING,
    ChangeKind.PROPERTY_TYPE_CHANGED: Severity.BREAKING,
    ChangeKind.PROPERTY_NULLABILITY_TIGHTENED: Severity.BREAKING,
    ChangeKind.PROPERTY_NULLABILITY_RELAXED: Severity.INFO,
    ChangeKind.PROBABLE_RENAME: Severity.BREAKING,
    ChangeKind.ENDPOINT_ROUTE_CHANGED: Severity.BREAKING,
    ChangeKind.ENDPOINT_REMOVED: Severity.BREAKING,
    ChangeKind.REQUEST_TYPE_CHANGED: Severity.BREAKING,
    ChangeKind.RESPONSE_TYPE_CHANGED: Severity.WARNING,
}


class Change(BaseModel):
    kind: ChangeKind
    severity: Severity
    contract_id: str
    detail: str
    old: str | None = None
    new: str | None = None
    # Advisory metadata only (e.g. AI rename confirmation); never affects severity.
    annotations: dict[str, object] = {}


def _make(
    kind: ChangeKind,
    contract_id: str,
    detail: str,
    old: str | None = None,
    new: str | None = None,
) -> Change:
    return Change(
        kind=kind,
        severity=_KIND_SEVERITY[kind],
        contract_id=contract_id,
        detail=detail,
        old=old,
        new=new,
    )


def diff(old: dict[str, Contract], new: dict[str, Contract]) -> list[Change]:
    """
    Compute a list of Changes between two contract snapshots.

    File-only moves (same content_hash, different file) produce no changes.
    """
    changes: list[Change] = []

    old_ids = set(old)
    new_ids = set(new)

    # --- Contract-level renames: removed contract with identical property set → added contract ---
    removed_ids = old_ids - new_ids
    added_ids = new_ids - old_ids

    contract_rename_map: dict[str, str] = {}  # old_id → new_id

    for old_id in list(removed_ids):
        old_c = old[old_id]
        if old_c.kind in (ContractKind.DTO, ContractKind.EVENT):
            for new_id in list(added_ids):
                new_c = new[new_id]
                if new_c.kind == old_c.kind and _props_identical(
                    old_c.properties, new_c.properties
                ):
                    contract_rename_map[old_id] = new_id
                    break

    for old_id, new_id in contract_rename_map.items():
        removed_ids.discard(old_id)
        added_ids.discard(new_id)
        changes.append(
            _make(
                ChangeKind.PROBABLE_RENAME,
                old_id,
                f"Contract '{old_id}' probably renamed to '{new_id}'",
                old=old_id,
                new=new_id,
            )
        )

    # --- Removed contracts ---
    for cid in sorted(removed_ids):
        changes.append(_make(ChangeKind.CONTRACT_REMOVED, cid, f"Contract '{cid}' was removed"))

    # --- Added contracts ---
    for cid in sorted(added_ids):
        changes.append(_make(ChangeKind.CONTRACT_ADDED, cid, f"Contract '{cid}' was added"))

    # --- Changed contracts ---
    for cid in sorted(old_ids & new_ids):
        old_c = old[cid]
        new_c = new[cid]

        # File move only (content unchanged) → skip
        if old_c.content_hash == new_c.content_hash:
            continue

        if old_c.kind == ContractKind.ENDPOINT:
            changes.extend(_diff_endpoint(old_c, new_c))
        else:
            changes.extend(_diff_properties(old_c, new_c))

    return changes


def _diff_endpoint(old_c: Contract, new_c: Contract) -> list[Change]:
    changes: list[Change] = []
    cid = old_c.id

    old_ep = old_c.endpoint
    new_ep = new_c.endpoint
    if old_ep is None or new_ep is None:
        return changes

    if old_ep.route != new_ep.route:
        changes.append(
            _make(
                ChangeKind.ENDPOINT_ROUTE_CHANGED,
                cid,
                f"Route changed from '{old_ep.route}' to '{new_ep.route}'",
                old=old_ep.route,
                new=new_ep.route,
            )
        )

    if old_ep.request_type != new_ep.request_type:
        changes.append(
            _make(
                ChangeKind.REQUEST_TYPE_CHANGED,
                cid,
                f"Request type changed from '{old_ep.request_type}' to '{new_ep.request_type}'",
                old=old_ep.request_type,
                new=new_ep.request_type,
            )
        )

    old_resp = old_ep.response_types
    new_resp = new_ep.response_types
    if old_resp != new_resp:
        changes.append(
            _make(
                ChangeKind.RESPONSE_TYPE_CHANGED,
                cid,
                f"Response types changed: {old_resp} → {new_resp}",
                old=str(old_resp),
                new=str(new_resp),
            )
        )

    return changes


def _diff_properties(old_c: Contract, new_c: Contract) -> list[Change]:
    changes: list[Change] = []
    cid = old_c.id

    old_props = {p.name: p for p in old_c.properties}
    new_props = {p.name: p for p in new_c.properties}

    removed_props = {k: v for k, v in old_props.items() if k not in new_props}
    added_props = {k: v for k, v in new_props.items() if k not in old_props}

    # Rename heuristic: pair removed + added with identical type/nullability/required
    rename_map: dict[str, str] = {}  # old_name → new_name
    ambiguous_removed: set[str] = set()

    for old_name, old_p in list(removed_props.items()):
        candidates = [
            new_name
            for new_name, new_p in added_props.items()
            if _prop_signature(old_p) == _prop_signature(new_p)
        ]
        if len(candidates) == 1:
            rename_map[old_name] = candidates[0]
        elif len(candidates) > 1:
            ambiguous_removed.add(old_name)

    for old_name, new_name in rename_map.items():
        del removed_props[old_name]
        del added_props[new_name]
        changes.append(
            _make(
                ChangeKind.PROBABLE_RENAME,
                cid,
                f"{old_c.name}.{old_name} probably renamed to {new_name}",
                old=old_name,
                new=new_name,
            )
        )

    # Removed (not renamed)
    for name in sorted(removed_props):
        if name not in ambiguous_removed:
            changes.append(
                _make(
                    ChangeKind.PROPERTY_REMOVED,
                    cid,
                    f"{old_c.name}.{name} was removed",
                    old=name,
                )
            )
        else:
            changes.append(
                _make(
                    ChangeKind.PROPERTY_REMOVED,
                    cid,
                    f"{old_c.name}.{name} was removed (ambiguous rename candidates exist)",
                    old=name,
                )
            )

    # Added
    for name, prop in sorted(added_props.items()):
        kind = (
            ChangeKind.PROPERTY_ADDED_REQUIRED
            if prop.required
            else ChangeKind.PROPERTY_ADDED_OPTIONAL
        )
        changes.append(_make(kind, cid, f"{new_c.name}.{name} was added", new=name))

    # Modified properties
    for name in sorted(set(old_props) & set(new_props)):
        old_p = old_props[name]
        new_p = new_props[name]
        if old_p == new_p:
            continue

        if old_p.type != new_p.type:
            changes.append(
                _make(
                    ChangeKind.PROPERTY_TYPE_CHANGED,
                    cid,
                    f"{old_c.name}.{name} type changed from '{old_p.type}' to '{new_p.type}'",
                    old=old_p.type,
                    new=new_p.type,
                )
            )

        if old_p.nullable != new_p.nullable:
            if old_p.nullable and not new_p.nullable:
                changes.append(
                    _make(
                        ChangeKind.PROPERTY_NULLABILITY_TIGHTENED,
                        cid,
                        f"{old_c.name}.{name} changed from nullable to non-nullable",
                    )
                )
            else:
                changes.append(
                    _make(
                        ChangeKind.PROPERTY_NULLABILITY_RELAXED,
                        cid,
                        f"{old_c.name}.{name} changed from non-nullable to nullable",
                    )
                )

    return changes


def _prop_signature(p: PropertyDef) -> tuple[str, bool, bool]:
    return (p.type, p.nullable, p.required)


def _props_identical(a: list[PropertyDef], b: list[PropertyDef]) -> bool:
    if len(a) != len(b):
        return False
    return sorted((p.name, p.type, p.nullable, p.required) for p in a) == sorted(
        (p.name, p.type, p.nullable, p.required) for p in b
    )
