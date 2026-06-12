"""Tests for C# contract extraction."""

from pathlib import Path

import pytest

from impact_agent.extractor.csharp import CSharpExtractor
from impact_agent.models import ContractKind


@pytest.fixture
def extractor() -> CSharpExtractor:
    """Create a C# extractor instance."""
    return CSharpExtractor()


@pytest.fixture
def fixtures_dir() -> Path:
    """Get the fixtures directory."""
    return Path(__file__).parent / "fixtures" / "csharp"


@pytest.fixture
def repo_root() -> Path:
    """Mock repo root for testing."""
    return Path("/mock/repo")


def test_plain_dto(extractor: CSharpExtractor, fixtures_dir: Path, repo_root: Path) -> None:
    """Test extraction of a plain DTO class with auto-properties."""
    source = (fixtures_dir / "plain_dto.cs").read_bytes()
    contracts = extractor.extract_file(repo_root, "Models/Invoice.cs", source)

    assert len(contracts) == 1
    contract = contracts[0]

    assert contract.kind == ContractKind.DTO
    assert contract.name == "Invoice"
    assert contract.namespace == "Billing.Models"
    assert contract.id == "dto:Billing.Models.Invoice"
    assert contract.file == "Models/Invoice.cs"

    # Check properties are sorted
    prop_names = [p.name for p in contract.properties]
    assert prop_names == sorted(prop_names)

    # Check specific properties
    props_by_name = {p.name: p for p in contract.properties}

    assert "Id" in props_by_name
    assert props_by_name["Id"].type == "Guid"
    assert props_by_name["Id"].required is True
    assert props_by_name["Id"].nullable is False

    assert "BillTo" in props_by_name
    assert props_by_name["BillTo"].type == "string"
    assert props_by_name["BillTo"].required is True

    assert "Amount" in props_by_name
    assert props_by_name["Amount"].type == "decimal"

    assert "DueDate" in props_by_name
    assert props_by_name["DueDate"].type == "DateTime"

    # Check content_hash is present
    assert len(contract.content_hash) == 64  # SHA256 hex digest


def test_nullable_dto(extractor: CSharpExtractor, fixtures_dir: Path, repo_root: Path) -> None:
    """Test extraction of nullable reference types."""
    source = (fixtures_dir / "nullable_dto.cs").read_bytes()
    contracts = extractor.extract_file(repo_root, "Models/Payment.cs", source)

    assert len(contracts) == 1
    contract = contracts[0]

    props_by_name = {p.name: p for p in contract.properties}

    # Non-nullable property
    assert props_by_name["Id"].nullable is False
    assert props_by_name["Id"].required is True

    # Nullable properties
    assert props_by_name["Notes"].nullable is True
    assert props_by_name["Notes"].required is False
    assert props_by_name["Notes"].type == "string"  # Type without the '?'

    assert props_by_name["Reference"].nullable is True
    assert props_by_name["Reference"].required is False


def test_required_keyword(extractor: CSharpExtractor, fixtures_dir: Path, repo_root: Path) -> None:
    """Test extraction of properties with 'required' keyword."""
    source = (fixtures_dir / "required_keyword.cs").read_bytes()
    contracts = extractor.extract_file(repo_root, "Models/Customer.cs", source)

    assert len(contracts) == 1
    contract = contracts[0]

    props_by_name = {p.name: p for p in contract.properties}

    # Required properties
    assert props_by_name["Id"].required is True
    assert props_by_name["Name"].required is True

    # Nullable but explicitly marked optional
    assert props_by_name["Email"].nullable is True
    assert props_by_name["Email"].required is False

    # Non-nullable value type is required
    assert props_by_name["AccountBalance"].required is True


def test_record_dto(extractor: CSharpExtractor, fixtures_dir: Path, repo_root: Path) -> None:
    """Test extraction of record types with positional parameters."""
    source = (fixtures_dir / "record_dto.cs").read_bytes()
    contracts = extractor.extract_file(repo_root, "Models/InvoiceRecord.cs", source)

    assert len(contracts) == 1
    contract = contracts[0]

    assert contract.kind == ContractKind.DTO
    assert contract.name == "InvoiceRecord"

    # Record parameters become properties
    props_by_name = {p.name: p for p in contract.properties}

    assert "Id" in props_by_name
    assert props_by_name["Id"].type == "Guid"
    assert props_by_name["Id"].required is True

    assert "BillTo" in props_by_name
    assert props_by_name["BillTo"].type == "string"

    assert "Amount" in props_by_name
    assert props_by_name["Amount"].type == "decimal"


def test_generics_dto(extractor: CSharpExtractor, fixtures_dir: Path, repo_root: Path) -> None:
    """Test extraction of generic types and collections."""
    source = (fixtures_dir / "generics_dto.cs").read_bytes()
    contracts = extractor.extract_file(repo_root, "Models/InvoiceWithLines.cs", source)

    # Should extract both classes
    assert len(contracts) == 2

    invoice_with_lines = next(c for c in contracts if c.name == "InvoiceWithLines")
    props_by_name = {p.name: p for p in invoice_with_lines.properties}

    # Check generic types are preserved
    assert "Lines" in props_by_name
    assert props_by_name["Lines"].type == "List<InvoiceLine>"

    assert "Taxes" in props_by_name
    assert props_by_name["Taxes"].type == "Dictionary<string, decimal>"


def test_inheritance_dto(extractor: CSharpExtractor, fixtures_dir: Path, repo_root: Path) -> None:
    """Test extraction of classes with inheritance."""
    source = (fixtures_dir / "inheritance_dto.cs").read_bytes()
    contracts = extractor.extract_file(repo_root, "Models/AuditableInvoice.cs", source)

    # Should extract both classes
    assert len(contracts) == 2

    base_entity = next(c for c in contracts if c.name == "BaseEntity")
    auditable = next(c for c in contracts if c.name == "AuditableInvoice")

    # Check base class has its properties
    base_props = {p.name for p in base_entity.properties}
    assert "Id" in base_props
    assert "CreatedAt" in base_props

    # Check derived class has its own properties
    derived_props = {p.name for p in auditable.properties}
    assert "BillTo" in derived_props
    assert "Amount" in derived_props

    # Check notes about inheritance
    assert auditable.notes is not None
    assert "BaseEntity" in auditable.notes


def test_controller_endpoints(
    extractor: CSharpExtractor, fixtures_dir: Path, repo_root: Path
) -> None:
    """Test extraction of controller endpoints."""
    source = (fixtures_dir / "controller.cs").read_bytes()
    contracts = extractor.extract_file(repo_root, "Api/PaymentsController.cs", source)

    # Should extract DTOs and endpoints
    endpoints = [c for c in contracts if c.kind == ContractKind.ENDPOINT]
    dtos = [c for c in contracts if c.kind == ContractKind.DTO]

    assert len(dtos) == 2  # CreatePaymentRequest and PaymentResponse
    assert len(endpoints) == 3  # GET, POST, DELETE

    # Check GET endpoint
    get_endpoint = next(e for e in endpoints if e.endpoint and e.endpoint.verb == "GET")
    assert get_endpoint.endpoint is not None
    assert get_endpoint.endpoint.route == "/api/v1/payments/{id}"
    assert get_endpoint.endpoint.request_type is None
    assert 200 in get_endpoint.endpoint.response_types
    assert get_endpoint.endpoint.response_types[200] == "PaymentResponse"

    # Check POST endpoint
    post_endpoint = next(e for e in endpoints if e.endpoint and e.endpoint.verb == "POST")
    assert post_endpoint.endpoint is not None
    assert post_endpoint.endpoint.route == "/api/v1/payments"
    assert post_endpoint.endpoint.request_type == "CreatePaymentRequest"
    assert 201 in post_endpoint.endpoint.response_types
    assert post_endpoint.endpoint.response_types[201] == "PaymentResponse"

    # Check DELETE endpoint
    delete_endpoint = next(e for e in endpoints if e.endpoint and e.endpoint.verb == "DELETE")
    assert delete_endpoint.endpoint is not None
    assert delete_endpoint.endpoint.route == "/api/v1/payments/{id}"
    assert 204 in delete_endpoint.endpoint.response_types


def test_event_dto(extractor: CSharpExtractor, fixtures_dir: Path, repo_root: Path) -> None:
    """Test extraction of event/message types."""
    source = (fixtures_dir / "event_dto.cs").read_bytes()
    contracts = extractor.extract_file(repo_root, "Events/PaymentCreatedEvent.cs", source)

    assert len(contracts) == 2

    # Check classes ending with Event or Message are marked as events
    payment_event = next(c for c in contracts if c.name == "PaymentCreatedEvent")
    assert payment_event.kind == ContractKind.EVENT
    assert payment_event.id == "event:Billing.Events.PaymentCreatedEvent"

    invoice_message = next(c for c in contracts if c.name == "InvoiceProcessedMessage")
    assert invoice_message.kind == ContractKind.EVENT
    assert invoice_message.id == "event:Billing.Events.InvoiceProcessedMessage"

    # Check properties are extracted
    props_by_name = {p.name: p for p in payment_event.properties}
    assert "PaymentId" in props_by_name
    assert "InvoiceId" in props_by_name
    assert "Amount" in props_by_name
    assert "Timestamp" in props_by_name


def test_ignore_nonpublic(extractor: CSharpExtractor, fixtures_dir: Path, repo_root: Path) -> None:
    """Test that non-public types and static classes are ignored."""
    source = (fixtures_dir / "ignore_nonpublic.cs").read_bytes()
    contracts = extractor.extract_file(repo_root, "Internal/Helpers.cs", source)

    # Should only extract PublicDto
    assert len(contracts) == 1
    assert contracts[0].name == "PublicDto"

    # Should not have private properties
    prop_names = {p.name for p in contracts[0].properties}
    assert "InternalId" not in prop_names
    assert "Name" in prop_names


def test_deterministic_hash(
    extractor: CSharpExtractor, fixtures_dir: Path, repo_root: Path
) -> None:
    """Test that content_hash is deterministic across multiple extractions."""
    source = (fixtures_dir / "plain_dto.cs").read_bytes()

    contracts1 = extractor.extract_file(repo_root, "Models/Invoice.cs", source)
    contracts2 = extractor.extract_file(repo_root, "Models/Invoice.cs", source)

    assert len(contracts1) == 1
    assert len(contracts2) == 1

    assert contracts1[0].content_hash == contracts2[0].content_hash


def test_deterministic_hash_different_file_path(
    extractor: CSharpExtractor, fixtures_dir: Path, repo_root: Path
) -> None:
    """Test that content_hash is stable across file moves (different paths)."""
    source = (fixtures_dir / "plain_dto.cs").read_bytes()

    contracts1 = extractor.extract_file(repo_root, "Models/Invoice.cs", source)
    contracts2 = extractor.extract_file(repo_root, "OtherPath/Invoice.cs", source)

    assert len(contracts1) == 1
    assert len(contracts2) == 1

    # Hash should be the same even though file path is different
    assert contracts1[0].content_hash == contracts2[0].content_hash

    # But file path should be different
    assert contracts1[0].file != contracts2[0].file


def test_parse_failure_returns_empty(extractor: CSharpExtractor, repo_root: Path) -> None:
    """Test that parse failures return empty list instead of raising."""
    invalid_source = b"this is not valid C# code { { {"

    contracts = extractor.extract_file(repo_root, "Invalid.cs", invalid_source)

    assert contracts == []


def test_forward_slashes_in_path(
    extractor: CSharpExtractor, fixtures_dir: Path, repo_root: Path
) -> None:
    """Test that file paths are normalized to use forward slashes."""
    source = (fixtures_dir / "plain_dto.cs").read_bytes()

    # Pass a path with backslashes
    contracts = extractor.extract_file(repo_root, r"Models\Nested\Invoice.cs", source)

    assert len(contracts) == 1
    # Should be normalized to forward slashes
    assert contracts[0].file == "Models/Nested/Invoice.cs"
