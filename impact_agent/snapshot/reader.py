"""Lock-file reading helpers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from impact_agent.config import ProjectConfig
from impact_agent.models import Contract

LOCK_FILENAME = "contracts.lock.json"


def lock_rel_path(config: ProjectConfig) -> str:
    return f"{config.settings.snapshot_dir}/{LOCK_FILENAME}"


def read_lock(repo_root: Path, config: ProjectConfig) -> dict[str, Any] | None:
    """Read the local lock file (auto-migrating old schemas in memory), or None.

    Raises UnsupportedSchemaError when the lock was written by a newer tool.
    """
    from impact_agent.schema.migrations import migrate_lock

    lock_file = repo_root / config.settings.snapshot_dir / LOCK_FILENAME
    if not lock_file.is_file():
        return None
    try:
        data: dict[str, Any] = json.loads(lock_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return migrate_lock(data)


def contracts_from_lock(lock: dict[str, Any]) -> dict[str, Contract]:
    """Parse the contracts section of a lock file into Contract models."""
    return {
        cid: Contract.model_validate(entry)
        for cid, entry in (lock.get("contracts") or {}).items()
    }
