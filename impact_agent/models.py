"""Core data models for impact-agent contract extraction."""

import hashlib
import json
from enum import StrEnum

from pydantic import BaseModel, Field, computed_field


class PropertyDef(BaseModel):
    """Represents a property in a DTO, Event, or similar contract."""

    name: str
    type: str  # normalized, e.g. "string", "Guid", "List<InvoiceLine>"
    nullable: bool  # from `?` annotation
    required: bool  # from `required` keyword or non-nullable + no default


class ContractKind(StrEnum):
    """Type of contract being extracted."""

    DTO = "dto"
    ENDPOINT = "endpoint"
    EVENT = "event"


class EndpointDef(BaseModel):
    """Represents an HTTP endpoint (controller action)."""

    verb: str  # GET/POST/...
    route: str  # full route incl. controller-level [Route] prefix
    request_type: str | None
    response_types: dict[int, str]  # status code -> type name


class Contract(BaseModel):
    """A single extracted contract (DTO, Event, or Endpoint)."""

    kind: ContractKind
    id: str  # "dto:Namespace.Invoice" | "endpoint:POST:/api/v1/payments"
    name: str
    namespace: str
    file: str  # repo-relative path, forward slashes
    properties: list[PropertyDef] = Field(default_factory=list)  # for DTO/EVENT
    endpoint: EndpointDef | None = None  # for ENDPOINT
    notes: str | None = None  # e.g., unresolved base class

    @computed_field  # type: ignore[prop-decorator]
    @property
    def content_hash(self) -> str:
        """
        Compute a stable hash of the contract content.

        Excludes `content_hash` and `file` fields to make hashes stable across file moves.
        Serializes with sorted keys for deterministic output.
        """
        # Create a dict with all fields except content_hash and file
        data = self.model_dump(exclude={"content_hash", "file"}, mode="python")
        # Serialize with sorted keys for deterministic output
        normalized = json.dumps(data, sort_keys=True, ensure_ascii=True)
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
