"""Repo scanner: expand globs, extract contracts, detect duplicates."""

from __future__ import annotations

import logging
from pathlib import Path

from impact_agent.config import ProjectConfig
from impact_agent.extractor.csharp import CSharpExtractor
from impact_agent.models import Contract

logger = logging.getLogger(__name__)

_SKIP_DIRS = {"bin", "obj", "node_modules", ".impact-agent"}
# Full scans above this file count parse in a process pool (Phase 6 perf pass).
_PARALLEL_THRESHOLD = 200

_worker_extractor: CSharpExtractor | None = None


class DuplicateContractError(Exception):
    """Raised when the same contract id is found in two different files."""


def _init_worker() -> None:
    global _worker_extractor
    _worker_extractor = CSharpExtractor()


def _extract_worker(args: tuple[str, bytes]) -> list[dict[str, object]]:
    rel, source = args
    assert _worker_extractor is not None
    contracts = _worker_extractor.extract_file(Path("."), rel, source)
    return [c.model_dump(mode="json") for c in contracts]


def _collect_files(repo_root: Path, config: ProjectConfig) -> list[Path]:
    files: set[Path] = set()
    for pattern in config.project.contract_sources:
        try:
            matches = repo_root.glob(pattern)
        except (ValueError, NotImplementedError) as exc:
            raise DuplicateContractError(
                f"Invalid contract_sources glob '{pattern}': {exc}"
            ) from exc
        for path in matches:
            if path.is_file() and not _is_skipped(path, repo_root):
                files.add(path)
    return sorted(files)


def scan_repo(repo_root: Path, config: ProjectConfig) -> list[Contract]:
    """Scan the repository and extract all contracts matching the configured globs."""
    files = _collect_files(repo_root, config)

    per_file: list[tuple[str, list[Contract]]] = []
    if len(files) >= _PARALLEL_THRESHOLD:
        per_file = _scan_parallel(repo_root, files)
    if not per_file:
        extractor = CSharpExtractor()
        for path in files:
            rel = path.relative_to(repo_root).as_posix()
            contracts = extractor.extract_file(repo_root, rel, path.read_bytes())
            per_file.append((rel, contracts))

    all_contracts: list[Contract] = []
    # id -> first file that defined it
    seen: dict[str, str] = {}
    for rel, contracts in per_file:
        for contract in contracts:
            if contract.id in seen:
                raise DuplicateContractError(
                    f"Duplicate contract id '{contract.id}' found in:\n"
                    f"  {seen[contract.id]}\n"
                    f"  {rel}"
                )
            seen[contract.id] = rel
            all_contracts.append(contract)

    return sorted(all_contracts, key=lambda c: c.id)


def _scan_parallel(repo_root: Path, files: list[Path]) -> list[tuple[str, list[Contract]]]:
    """Parse files in a process pool; returns [] to signal sequential fallback."""
    from concurrent.futures import ProcessPoolExecutor

    jobs = [(p.relative_to(repo_root).as_posix(), p.read_bytes()) for p in files]
    try:
        with ProcessPoolExecutor(initializer=_init_worker) as pool:
            results = list(pool.map(_extract_worker, jobs, chunksize=16))
    except Exception as exc:  # noqa: BLE001 - any pool failure falls back to sequential
        logger.warning("Parallel scan failed (%s); falling back to sequential.", exc)
        return []

    return [
        (rel, [Contract.model_validate(d) for d in dumps])
        for (rel, _), dumps in zip(jobs, results, strict=True)
    ]


def _is_skipped(path: Path, repo_root: Path) -> bool:
    """Return True if any part of the path (relative to repo_root) is a skip-dir."""
    try:
        rel = path.relative_to(repo_root)
    except ValueError:
        return False
    return any(part in _SKIP_DIRS for part in rel.parts)
