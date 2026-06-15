"""Static suggested-action and validation-step tables, keyed by change kind.

Phase 4: keys are (ChangeKind, ContractKind) with fallback to ChangeKind alone.
Deterministic boilerplate; Phase 5 AI advice augments but never replaces this.
"""

from __future__ import annotations

from impact_agent.diff.engine import ChangeKind
from impact_agent.models import ContractKind

_ACTIONS: dict[ChangeKind, str] = {
    ChangeKind.CONTRACT_ADDED: "No action required; new contract available.",
    ChangeKind.CONTRACT_REMOVED: "Remove or replace usages of this contract before upgrading.",
    ChangeKind.PROPERTY_ADDED_OPTIONAL: "No action required; property is optional.",
    ChangeKind.PROPERTY_ADDED_REQUIRED: "Populate the new required property in all producers.",
    ChangeKind.PROPERTY_REMOVED: "Remove references to the deleted property; check mappings.",
    ChangeKind.PROPERTY_TYPE_CHANGED: "Update field type in consumer models and mappings.",
    ChangeKind.PROPERTY_NULLABILITY_TIGHTENED: (
        "Ensure the value is always supplied; null is no longer accepted."
    ),
    ChangeKind.PROPERTY_NULLABILITY_RELAXED: "Handle possible null values in consumers.",
    ChangeKind.PROBABLE_RENAME: "Update field mapping to the new name; regenerate clients.",
    ChangeKind.ENDPOINT_ROUTE_CHANGED: "Update client base routes; regenerate API clients.",
    ChangeKind.ENDPOINT_REMOVED: "Migrate callers to a replacement endpoint before upgrading.",
    ChangeKind.REQUEST_TYPE_CHANGED: "Update request payload construction; regenerate clients.",
    ChangeKind.RESPONSE_TYPE_CHANGED: "Verify response deserialization still binds correctly.",
}

_KIND_ACTIONS: dict[tuple[ChangeKind, ContractKind], str] = {
    (ChangeKind.PROBABLE_RENAME, ContractKind.EVENT): (
        "Update event handler bindings to the new field name; replay a sample message."
    ),
    (ChangeKind.PROPERTY_REMOVED, ContractKind.EVENT): (
        "Remove the field from event handlers; verify older queued messages still process."
    ),
    (ChangeKind.CONTRACT_REMOVED, ContractKind.EVENT): (
        "Unsubscribe consumers; drain queues before removing the event."
    ),
    (ChangeKind.PROBABLE_RENAME, ContractKind.ENDPOINT): (
        "Regenerate the API client; update field mapping in request/response models."
    ),
}

_VALIDATIONS: dict[ChangeKind, list[str]] = {
    ChangeKind.PROBABLE_RENAME: [
        "Contract test: deserialize a provider sample payload in each consumer.",
        "Search consumers for the old name as a string literal "
        "(serialization attributes, column maps).",
    ],
    ChangeKind.PROPERTY_TYPE_CHANGED: [
        "Round-trip serialize/deserialize a sample payload with boundary values.",
        "Check database column types and ORM mappings in consumers.",
    ],
    ChangeKind.PROPERTY_REMOVED: [
        "Search consumers for references to the removed property.",
        "Deserialize a new provider payload in each consumer and assert no binding errors.",
    ],
    ChangeKind.PROPERTY_ADDED_REQUIRED: [
        "Verify every producer code path populates the new required property.",
    ],
    ChangeKind.CONTRACT_REMOVED: [
        "Search consumers for any reference to the removed contract type.",
    ],
    ChangeKind.ENDPOINT_ROUTE_CHANGED: [
        "API contract test: call the new route from each consumer's client.",
        "Check reverse proxies / gateways for hardcoded routes.",
    ],
    ChangeKind.ENDPOINT_REMOVED: [
        "Search consumer clients for calls to the removed route.",
    ],
    ChangeKind.REQUEST_TYPE_CHANGED: [
        "Regenerate API clients and compile consumers against them.",
    ],
    ChangeKind.RESPONSE_TYPE_CHANGED: [
        "Deserialize a live response in each consumer and assert field bindings.",
    ],
}

_KIND_VALIDATIONS: dict[tuple[ChangeKind, ContractKind], list[str]] = {
    (ChangeKind.PROBABLE_RENAME, ContractKind.EVENT): [
        "Replay a recorded event through each consumer's handler.",
        "Consumer-driven contract test on the message schema.",
    ],
    (ChangeKind.PROPERTY_TYPE_CHANGED, ContractKind.EVENT): [
        "Replay recorded events; verify deserialization of the changed field.",
    ],
}


def suggest_action(kind: ChangeKind, contract_kind: ContractKind | None = None) -> str:
    if contract_kind is not None and (kind, contract_kind) in _KIND_ACTIONS:
        return _KIND_ACTIONS[(kind, contract_kind)]
    return _ACTIONS.get(kind, "Review the change manually.")


def suggest_validation(kind: ChangeKind, contract_kind: ContractKind | None = None) -> list[str]:
    if contract_kind is not None and (kind, contract_kind) in _KIND_VALIDATIONS:
        return _KIND_VALIDATIONS[(kind, contract_kind)]
    return _VALIDATIONS.get(kind, [])
