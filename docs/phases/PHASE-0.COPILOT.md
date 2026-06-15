# Copilot Instructions — Phase 0: Project Setup & C# Extraction Spike

## Project context

You are building **impact-agent**, a Python CLI tool that performs cross-repository impact analysis for .NET/C# services. Each monitored repo carries a generated contract snapshot (`.impact-agent/contracts/api-contracts.md` + `contracts.lock.json`). The agent diffs snapshots locally and across linked repos to warn about breaking API contract changes.

This phase has two goals only:
1. Scaffold the Python package correctly.
2. **Prove that tree-sitter can reliably extract C# contracts** before anything is built on top of it.

Do not build snapshot writing, diffing, or CLI commands beyond a stub in this phase.

## Conventions (apply to all phases)

- Python 3.11+, `pyproject.toml` with `hatchling` build backend.
- Dependencies: `typer`, `pydantic>=2`, `GitPython`, `tree-sitter`, `tree-sitter-c-sharp`, `jinja2`, `pyyaml`. Dev: `pytest`, `ruff`, `mypy`.
- All public functions typed; `mypy --strict` must pass on `impact_agent/`.
- ruff config: line length 100, rules `E,F,I,UP,B`.
- Tests live in `tests/`, fixtures in `tests/fixtures/csharp/`. Every extractor behavior gets a fixture file + expected-output assertion.
- Deterministic output everywhere: sort all collections before serializing.
- No network calls in this phase.

## Tasks

### 1. Scaffold

Create this structure (empty modules with docstrings where not yet implemented):

```
impact-agent/
├── pyproject.toml
├── README.md
├── impact_agent/
│   ├── __init__.py            # __version__ = "0.1.0"
│   ├── cli.py                 # typer app, only `version` command for now
│   ├── models.py
│   └── extractor/
│       ├── __init__.py
│       ├── base.py
│       └── csharp.py
└── tests/
    ├── fixtures/csharp/
    └── test_extractor_csharp.py
```

### 2. Core models (`models.py`)

Pydantic models — these are the contract for every later phase, so get them right:

```python
class PropertyDef(BaseModel):
    name: str
    type: str                  # normalized, e.g. "string", "Guid", "List<InvoiceLine>"
    nullable: bool             # from `?` annotation
    required: bool             # from `required` keyword or non-nullable + no default

class ContractKind(StrEnum):
    DTO = "dto"
    ENDPOINT = "endpoint"
    EVENT = "event"

class EndpointDef(BaseModel):
    verb: str                  # GET/POST/...
    route: str                 # full route incl. controller-level [Route] prefix
    request_type: str | None
    response_types: dict[int, str]   # status code -> type name

class Contract(BaseModel):
    kind: ContractKind
    id: str                    # "dto:Namespace.Invoice" | "endpoint:POST:/api/v1/payments"
    name: str
    namespace: str
    file: str                  # repo-relative path, forward slashes
    properties: list[PropertyDef] = []      # for DTO/EVENT
    endpoint: EndpointDef | None = None     # for ENDPOINT
    content_hash: str          # sha256 of normalized contract JSON (not raw file text)
```

`content_hash` rule: serialize the contract (excluding `content_hash` and `file`) with sorted keys, hash that. This makes hashes stable across file moves.

### 3. Extractor interface (`extractor/base.py`)

```python
class LanguageExtractor(Protocol):
    def extract_file(self, repo_root: Path, rel_path: str, source: bytes) -> list[Contract]: ...
```

### 4. C# extractor spike (`extractor/csharp.py`)

Use `tree_sitter_c_sharp` grammar. Must handle, with a fixture for each:

1. **Plain class DTO** — public class, auto-properties (`public string BillTo { get; set; }`).
2. **Nullable reference types** — `public string? Notes { get; set; }` → `nullable=True`.
3. **`required` keyword** — `public required string Id { get; set; }` → `required=True`.
4. **Records** — `public record Invoice(Guid Id, string BillTo);` positional parameters become properties.
5. **Generics & collections** — `List<InvoiceLine>`, `Dictionary<string, decimal>` preserved verbatim after whitespace normalization.
6. **Inheritance (one level)** — if base class is in the same file, include inherited public properties; if not resolvable, record base class name in a `notes` field (add to model) and do not fail.
7. **Controllers** — class with `[ApiController]` or name ending in `Controller`:
   - Controller-level `[Route("api/v1/[controller]")]` resolved (`[controller]` token replaced by class name minus `Controller`, lower-cased).
   - Action attributes `[HttpGet("...")]`, `[HttpPost]`, etc. → `EndpointDef`.
   - Request type = first parameter annotated `[FromBody]` (else first complex parameter). Response types from `[ProducesResponseType(typeof(X), 201)]`; default `{200: return_type}` when absent, unwrapping `ActionResult<T>` / `Task<T>`.
8. **Events** — classes whose name ends with `Event` or `Message` → `kind=EVENT`.
9. **Things to ignore** — non-public types, static classes, interfaces (for now), nested private classes, properties with non-public setters still count (getter visibility is what consumers see).

If a file fails to parse, return `[]` and log a warning with file path — never raise out of `extract_file`.

### 5. Spike report

Write `docs/spike-report.md` summarizing: constructs covered, constructs that required workarounds, constructs deferred (e.g., primary constructors on classes, partial classes), and a go/no-go recommendation on whether a Roslyn subprocess fallback is needed. Be honest — Phase 1 builds directly on this.

### 6. CLI stub

`impact-agent version` prints the version. Wire console script `impact-agent = impact_agent.cli:app` in pyproject.

## Acceptance criteria

- `pip install -e ".[dev]" && pytest` passes; ≥ 9 extractor tests (one per construct above).
- `mypy --strict impact_agent` and `ruff check` clean.
- Running the extractor twice on the same fixture yields identical `content_hash` values (determinism test included).
- `docs/spike-report.md` exists with the go/no-go call.

## Out of scope (do NOT implement)

Snapshot files, config.yaml, git integration, diffing, linked repos, AI. Stubs only.
