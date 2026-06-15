"""C# contract extractor using tree-sitter."""

import logging
import re
from pathlib import Path

from tree_sitter import Language, Node, Parser, Tree
from tree_sitter_c_sharp import language

from impact_agent.models import Contract, ContractKind, EndpointDef, PropertyDef

logger = logging.getLogger(__name__)

# Initialize tree-sitter C# language (cached at module level)
CS_LANGUAGE = Language(language())


def _normalize_encoding(source: bytes) -> bytes:
    """Convert BOM-prefixed UTF-8/UTF-16 sources to plain UTF-8 for tree-sitter."""
    if source.startswith(b"\xff\xfe") or source.startswith(b"\xfe\xff"):
        return source.decode("utf-16").encode("utf-8")
    if source.startswith(b"\xef\xbb\xbf"):
        return source[3:]
    return source


class CSharpExtractor:
    """Extracts API contracts from C# source files using tree-sitter."""

    def __init__(self) -> None:
        """Initialize the C# extractor."""
        self.parser = Parser(CS_LANGUAGE)

    def extract_file(self, repo_root: Path, rel_path: str, source: bytes) -> list[Contract]:
        """
        Extract contracts from a C# source file.

        Args:
            repo_root: The root directory of the repository
            rel_path: Relative path from repo_root to the source file
            source: Raw bytes of the source file

        Returns:
            List of extracted contracts, empty list on parse failure
        """
        try:
            source = _normalize_encoding(source)
            tree = self.parser.parse(source)
            if tree.root_node.has_error:
                logger.warning(f"Parse errors in {rel_path}, skipping")
                return []

            # Normalize rel_path to use forward slashes
            normalized_path = rel_path.replace("\\", "/")

            return self._extract_contracts(tree, source, normalized_path)
        except Exception as e:
            logger.warning(f"Failed to extract contracts from {rel_path}: {e}")
            return []

    def _extract_contracts(self, tree: Tree, source: bytes, file_path: str) -> list[Contract]:
        """Extract all contracts from the parse tree."""
        contracts: list[Contract] = []

        # Find the namespace
        namespace = self._find_namespace(tree.root_node, source)

        # Find all public class declarations
        classes = self._find_public_classes(tree.root_node)

        for class_node in classes:
            class_contracts = self._extract_from_class(class_node, source, namespace, file_path)
            contracts.extend(class_contracts)

        return contracts

    def _find_namespace(self, node: Node, source: bytes) -> str:
        """Find the namespace declaration."""
        # Look for namespace_declaration or file_scoped_namespace_declaration
        for child in node.children:
            if child.type in ("namespace_declaration", "file_scoped_namespace_declaration"):
                # Get the name node
                name_node = child.child_by_field_name("name")
                if name_node:
                    return self._get_text(name_node, source)

        return ""

    def _find_public_classes(self, node: Node) -> list[Node]:
        """Find all public class and record declarations in the tree."""
        classes: list[Node] = []

        def visit(n: Node) -> None:
            if n.type in ("class_declaration", "record_declaration"):
                # Check if public
                if self._is_public(n):
                    classes.append(n)
            # Recurse
            for child in n.children:
                visit(child)

        visit(node)
        return classes

    def _is_public(self, class_node: Node) -> bool:
        """Check if a class has public modifier."""
        for child in class_node.children:
            if child.type == "modifier":
                for mod_child in child.children:
                    if mod_child.type == "public":
                        return True
        return False

    def _is_static(self, class_node: Node) -> bool:
        """Check if a class has static modifier."""
        for child in class_node.children:
            if child.type == "modifier":
                for mod_child in child.children:
                    if mod_child.type == "static":
                        return True
        return False

    def _extract_from_class(
        self,
        class_node: Node,
        source: bytes,
        namespace: str,
        file_path: str,
    ) -> list[Contract]:
        """Extract contracts from a class node."""
        # Skip static classes
        if self._is_static(class_node):
            return []

        class_name = self._get_class_name(class_node, source)
        if not class_name:
            return []

        full_name = f"{namespace}.{class_name}" if namespace else class_name

        # Check if it's a controller
        if self._is_controller(class_node, source, class_name):
            return self._extract_endpoints(class_node, source, namespace, class_name, file_path)

        # Check if it's an event/message
        if class_name.endswith("Event") or class_name.endswith("Message"):
            kind = ContractKind.EVENT
            contract_id = f"event:{full_name}"
        else:
            kind = ContractKind.DTO
            contract_id = f"dto:{full_name}"

        # Extract properties
        properties = self._extract_properties(class_node, source)

        # Check for base class
        base_class = self._get_base_class(class_node, source)
        notes = None
        if base_class:
            # Try to find base class in the same file
            # For simplicity in this spike, we just note it
            notes = f"Inherits from {base_class}"

        contract = Contract(
            kind=kind,
            id=contract_id,
            name=class_name,
            namespace=namespace,
            file=file_path,
            properties=sorted(properties, key=lambda p: p.name),  # Sort for determinism
            notes=notes,
        )

        return [contract]

    def _get_class_name(self, class_node: Node, source: bytes) -> str:
        """Get the name of a class."""
        name_node = class_node.child_by_field_name("name")
        if name_node:
            return self._get_text(name_node, source)
        return ""

    def _get_base_class(self, class_node: Node, source: bytes) -> str | None:
        """Get the base class name if present."""
        # Look for base_list child node (not a field)
        for child in class_node.children:
            if child.type == "base_list":
                # base_list contains : followed by base types
                for item in child.children:
                    # Skip the colon
                    if item.type == ":":
                        continue
                    # Get the first identifier (base class name)
                    if item.type in ("identifier", "qualified_name"):
                        return self._get_text(item, source)
        return None

    def _is_controller(
        self, class_node: Node, source: bytes, class_name: str
    ) -> bool:
        """Check if a class is a controller."""
        # Check name
        if class_name.endswith("Controller"):
            return True

        # Check for [ApiController] attribute
        attrs = self._get_attributes(class_node, source)
        return "ApiController" in attrs

    def _get_attributes(
        self, node: Node, source: bytes
    ) -> list[str]:
        """Get attribute names from a node."""
        attrs: list[str] = []

        # Look for attribute_list nodes as direct children
        for child in node.children:
            if child.type == "attribute_list":
                # Extract attribute names
                for attr_node in child.children:
                    if attr_node.type == "attribute":
                        # Get the attribute name - it's either a direct identifier
                        # or has a name field
                        name_node = attr_node.child_by_field_name("name")
                        if name_node:
                            attr_name = self._get_text(name_node, source)
                        else:
                            # Try getting first identifier child
                            for attr_child in attr_node.children:
                                if attr_child.type in ("identifier", "qualified_name"):
                                    attr_name = self._get_text(attr_child, source)
                                    break
                            else:
                                continue
                        attrs.append(attr_name)

        return attrs

    def _extract_endpoints(
        self,
        class_node: Node,
        source: bytes,
        namespace: str,
        class_name: str,
        file_path: str,
    ) -> list[Contract]:
        """Extract endpoint contracts from a controller class."""
        contracts: list[Contract] = []

        # Get controller-level route
        controller_route = self._get_controller_route(class_node, source, class_name)

        # Find all public methods
        body = class_node.child_by_field_name("body")
        if not body:
            return []

        for member in body.children:
            if member.type == "method_declaration":
                if self._is_public_method(member):
                    endpoint = self._extract_endpoint(
                        member, source, controller_route, namespace, class_name, file_path
                    )
                    if endpoint:
                        contracts.append(endpoint)

        return contracts

    def _get_controller_route(
        self, class_node: Node, source: bytes, class_name: str
    ) -> str:
        """Get the controller-level route prefix."""
        # Look for attribute_list nodes as direct children
        for child in class_node.children:
            if child.type == "attribute_list":
                route = self._parse_route_attribute(child, source)
                if route:
                    # Replace [controller] token
                    controller_name = class_name.replace("Controller", "").lower()
                    route = route.replace("[controller]", controller_name)
                    return route

        return ""

    def _parse_route_attribute(
        self, attr_list_node: Node, source: bytes
    ) -> str | None:
        """Parse Route attribute to get the route string."""
        for attr_node in attr_list_node.children:
            if attr_node.type == "attribute":
                name_node = attr_node.child_by_field_name("name")
                if name_node and "Route" in self._get_text(name_node, source):
                    # Look for argument_list
                    for child in attr_node.children:
                        if child.type == "attribute_argument_list":
                            # Get first argument (the route string)
                            for arg in child.children:
                                if arg.type == "attribute_argument":
                                    # Get the expression
                                    expr = arg.child(0)
                                    if expr and expr.type == "string_literal":
                                        text = self._get_text(expr, source)
                                        # Remove quotes
                                        return text.strip('"')
        return None

    def _is_public_method(self, method_node: Node) -> bool:
        """Check if a method is public."""
        for child in method_node.children:
            if child.type == "modifier":
                for mod_child in child.children:
                    if mod_child.type == "public":
                        return True
        return False

    def _extract_endpoint(
        self,
        method_node: Node,
        source: bytes,
        controller_route: str,
        namespace: str,
        class_name: str,
        file_path: str,
    ) -> Contract | None:
        """Extract an endpoint contract from a method."""
        # Get HTTP verb and route from attributes
        verb, route_suffix = self._get_http_verb_and_route(method_node, source)
        if not verb:
            return None

        # Combine routes
        if route_suffix:
            full_route = f"{controller_route}/{route_suffix}"
        else:
            full_route = controller_route

        # Normalize slashes
        full_route = full_route.replace("//", "/")
        if not full_route.startswith("/"):
            full_route = f"/{full_route}"
        # Remove trailing slash unless it's just "/"
        if full_route.endswith("/") and len(full_route) > 1:
            full_route = full_route.rstrip("/")

        # Get method name
        name_node = method_node.child_by_field_name("name")
        if not name_node:
            return None
        method_name = self._get_text(name_node, source)

        # Get request type (first [FromBody] parameter or first complex parameter)
        request_type = self._get_request_type(method_node, source)

        # Get response types
        response_types = self._get_response_types(method_node, source)

        endpoint_def = EndpointDef(
            verb=verb,
            route=full_route,
            request_type=request_type,
            response_types=response_types,
        )

        contract_id = f"endpoint:{verb}:{full_route}"
        if namespace:
            full_name = f"{namespace}.{class_name}.{method_name}"
        else:
            full_name = f"{class_name}.{method_name}"

        return Contract(
            kind=ContractKind.ENDPOINT,
            id=contract_id,
            name=full_name,
            namespace=namespace,
            file=file_path,
            endpoint=endpoint_def,
        )

    def _get_http_verb_and_route(
        self, method_node: Node, source: bytes
    ) -> tuple[str, str]:
        """Get HTTP verb and route suffix from method attributes."""
        # Look for [HttpGet], [HttpPost], etc. as children
        for child in method_node.children:
            if child.type == "attribute_list":
                for attr_node in child.children:
                    if attr_node.type == "attribute":
                        # Get attribute name
                        attr_name = None
                        name_node = attr_node.child_by_field_name("name")
                        if name_node:
                            attr_name = self._get_text(name_node, source)
                        else:
                            # Try getting first identifier child
                            for attr_child in attr_node.children:
                                if attr_child.type in ("identifier", "qualified_name"):
                                    attr_name = self._get_text(attr_child, source)
                                    break

                        if attr_name:
                            # Check for Http verbs
                            for verb in ["GET", "POST", "PUT", "DELETE", "PATCH"]:
                                http_capitalized = f"Http{verb.capitalize()}"
                                http_titled = f"Http{verb.title()}"
                                if http_capitalized in attr_name or http_titled in attr_name:
                                    # Get route from attribute argument
                                    route = self._get_attribute_string_arg(attr_node, source)
                                    return verb, route or ""

        return "", ""

    def _get_attribute_string_arg(
        self, attr_node: Node, source: bytes
    ) -> str | None:
        """Get the first string argument from an attribute."""
        for child in attr_node.children:
            if child.type == "attribute_argument_list":
                for arg in child.children:
                    if arg.type == "attribute_argument":
                        expr = arg.child(0)
                        if expr and expr.type == "string_literal":
                            text = self._get_text(expr, source)
                            return text.strip('"')
        return None

    def _get_request_type(self, method_node: Node, source: bytes) -> str | None:
        """Get the request type from method parameters."""
        params = method_node.child_by_field_name("parameters")
        if not params:
            return None

        # Look for [FromBody] parameter
        for param in params.children:
            if param.type == "parameter":
                # Check for FromBody attribute
                has_from_body = False
                for child in param.children:
                    if child.type == "attribute_list":
                        for attr in child.children:
                            if attr.type == "attribute":
                                name_node = attr.child_by_field_name("name")
                                if name_node and "FromBody" in self._get_text(name_node, source):
                                    has_from_body = True
                                    break

                if has_from_body:
                    # Get the type
                    type_node = param.child_by_field_name("type")
                    if type_node:
                        return self._normalize_type(type_node, source)

        # Fall back to first complex parameter
        for param in params.children:
            if param.type == "parameter":
                type_node = param.child_by_field_name("type")
                if type_node:
                    type_str = self._normalize_type(type_node, source)
                    # Check if it's a complex type (not a primitive)
                    if type_str and not self._is_primitive_type(type_str):
                        return type_str

        return None

    def _is_primitive_type(self, type_str: str) -> bool:
        """Check if a type string represents a primitive type."""
        primitives = {
            "int", "long", "short", "byte", "sbyte",
            "uint", "ulong", "ushort",
            "float", "double", "decimal",
            "bool", "char", "string",
            "Guid", "DateTime", "DateTimeOffset", "TimeSpan",
        }
        # Remove nullable marker for check
        base_type = type_str.rstrip("?")
        return base_type in primitives

    def _get_response_types(
        self, method_node: Node, source: bytes
    ) -> dict[int, str]:
        """Get response types from ProducesResponseType attributes or return type."""
        response_types: dict[int, str] = {}

        # Look for [ProducesResponseType] attributes as children
        for child in method_node.children:
            if child.type == "attribute_list":
                for attr_node in child.children:
                    if attr_node.type == "attribute":
                        # Get attribute name
                        attr_name = None
                        name_node = attr_node.child_by_field_name("name")
                        if name_node:
                            attr_name = self._get_text(name_node, source)
                        else:
                            # Try getting first identifier child
                            for attr_child in attr_node.children:
                                if attr_child.type in ("identifier", "qualified_name"):
                                    attr_name = self._get_text(attr_child, source)
                                    break

                        if attr_name and "ProducesResponseType" in attr_name:
                            # Parse typeof(X), status_code
                            result = self._parse_produces_response_type(attr_node, source)
                            status, type_name = result
                            if status:
                                # Use empty string for void responses (no type)
                                response_types[status] = type_name or ""

        # If no explicit response types, use return type for 200
        if not response_types:
            return_type = self._get_return_type(method_node, source)
            if return_type:
                response_types[200] = return_type

        return response_types

    def _parse_produces_response_type(
        self, attr_node: Node, source: bytes
    ) -> tuple[int | None, str | None]:
        """Parse ProducesResponseType attribute arguments."""
        # Look for typeof(X) and status code
        type_name = None
        status_code = None

        for child in attr_node.children:
            if child.type == "attribute_argument_list":
                for arg in child.children:
                    if arg.type == "attribute_argument":
                        expr = arg.child(0)
                        if expr:
                            # Check for typeof expression
                            if expr.type == "typeof_expression":
                                type_node = expr.child_by_field_name("type")
                                if type_node:
                                    type_name = self._normalize_type(type_node, source)
                            # Check for integer literal (status code)
                            elif expr.type == "integer_literal":
                                try:
                                    status_code = int(self._get_text(expr, source))
                                except ValueError:
                                    pass

        return status_code, type_name

    def _get_return_type(self, method_node: Node, source: bytes) -> str | None:
        """Get the return type of a method, unwrapping Task<T> and ActionResult<T>."""
        type_node = method_node.child_by_field_name("type")
        if not type_node:
            return None

        type_str = self._normalize_type(type_node, source)

        # Unwrap Task<T>
        if type_str.startswith("Task<") and type_str.endswith(">"):
            type_str = type_str[5:-1]

        # Unwrap ActionResult<T> or IActionResult
        if type_str.startswith("ActionResult<") and type_str.endswith(">"):
            type_str = type_str[13:-1]
        elif type_str in ("ActionResult", "IActionResult"):
            return None

        return type_str if type_str != "void" else None

    def _extract_properties(
        self, class_node: Node, source: bytes
    ) -> list[PropertyDef]:
        """Extract properties from a class."""
        properties: list[PropertyDef] = []

        # Check if it's a record with positional parameters
        if self._is_record(class_node):
            record_props = self._extract_record_properties(class_node, source)
            properties.extend(record_props)

        # Extract regular properties from body
        body = class_node.child_by_field_name("body")
        if body:
            for member in body.children:
                if member.type == "property_declaration":
                    prop = self._extract_property(member, source)
                    if prop:
                        properties.append(prop)

        return properties

    def _is_record(self, class_node: Node) -> bool:
        """Check if a class is declared as a record."""
        # Check if the node itself is a record_declaration
        if class_node.type == "record_declaration":
            return True

        # Look for record keyword in children
        for child in class_node.children:
            if child.type == "record":
                return True

        return False

    def _extract_record_properties(
        self, class_node: Node, source: bytes
    ) -> list[PropertyDef]:
        """Extract properties from a record's parameter list."""
        properties: list[PropertyDef] = []

        # Look for parameter_list in the class declaration
        for child in class_node.children:
            if child.type == "parameter_list":
                for param in child.children:
                    if param.type == "parameter":
                        prop = self._extract_record_parameter(param, source)
                        if prop:
                            properties.append(prop)

        return properties

    def _extract_record_parameter(
        self, param_node: Node, source: bytes
    ) -> PropertyDef | None:
        """Extract a property from a record parameter."""
        type_node = param_node.child_by_field_name("type")
        name_node = param_node.child_by_field_name("name")

        if not type_node or not name_node:
            return None

        type_str = self._normalize_type(type_node, source)
        name = self._get_text(name_node, source)

        nullable = type_str.endswith("?")
        if nullable:
            type_str = type_str[:-1]

        # Record parameters are generally required
        required = not nullable

        return PropertyDef(
            name=name,
            type=type_str,
            nullable=nullable,
            required=required,
        )

    def _extract_property(
        self, prop_node: Node, source: bytes
    ) -> PropertyDef | None:
        """Extract a property definition."""
        # Check if public (we include properties even with non-public setters)
        is_public = False
        is_required = False

        for child in prop_node.children:
            if child.type == "modifier":
                for mod_child in child.children:
                    if mod_child.type == "public":
                        is_public = True
                    elif mod_child.type == "required":
                        is_required = True

        if not is_public:
            return None

        type_node = prop_node.child_by_field_name("type")
        name_node = prop_node.child_by_field_name("name")

        if not type_node or not name_node:
            return None

        type_str = self._normalize_type(type_node, source)
        name = self._get_text(name_node, source)

        nullable = type_str.endswith("?")
        if nullable:
            type_str = type_str[:-1]

        # Property is required if it has 'required' keyword or is non-nullable
        required = is_required or not nullable

        return PropertyDef(
            name=name,
            type=type_str,
            nullable=nullable,
            required=required,
        )

    def _normalize_type(self, type_node: Node, source: bytes) -> str:
        """Normalize a type string, preserving generics and removing extra whitespace."""
        type_str = self._get_text(type_node, source)

        # Normalize whitespace in generics
        type_str = re.sub(r"\s*<\s*", "<", type_str)
        type_str = re.sub(r"\s*>\s*", ">", type_str)
        type_str = re.sub(r"\s*,\s*", ", ", type_str)

        return type_str.strip()

    def _get_text(self, node: Node, source: bytes) -> str:
        """Get the text content of a node."""
        return source[node.start_byte : node.end_byte].decode("utf-8")
