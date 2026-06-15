"""Lock-file schema migrations.

History:
- v1: Phase 1 shape (version, generated_at, commit, tool_version, contracts).
- v2: adds the top-level "consumes" block publishing consumption declarations
  (Phase 3). v1 locks migrate by adding an empty consumes list.

Reading an older version auto-migrates in memory; the file is rewritten at the
next update/scan. Unknown future versions raise UnsupportedSchemaError.
"""

from __future__ import annotations

from typing import Any

CURRENT_LOCK_VERSION = "2"


class UnsupportedSchemaError(Exception):
    """Raised when a lock file's schema version is newer than this tool supports."""


def _migrate_v1_to_v2(lock: dict[str, Any]) -> dict[str, Any]:
    lock = dict(lock)
    lock.setdefault("consumes", [])
    lock["version"] = "2"
    return lock


_MIGRATIONS = {
    "1": _migrate_v1_to_v2,
}


def migrate_lock(lock: dict[str, Any]) -> dict[str, Any]:
    """Migrate a parsed lock dict to the current schema version in memory.

    Raises UnsupportedSchemaError for versions newer than CURRENT_LOCK_VERSION.
    """
    version = str(lock.get("version", "1"))
    seen: set[str] = set()
    while version != CURRENT_LOCK_VERSION:
        if version in seen:  # defensive: malformed migration chain
            raise UnsupportedSchemaError(f"migration loop at schema v{version}")
        seen.add(version)
        migration = _MIGRATIONS.get(version)
        if migration is None:
            raise UnsupportedSchemaError(
                f"snapshot schema v{version} is not supported by this version of "
                "impact-agent; upgrade impact-agent."
            )
        lock = migration(lock)
        version = str(lock.get("version", "?"))
    return lock
