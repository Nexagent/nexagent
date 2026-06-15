"""Bounded context assembly for AI prompts.

The snapshot architecture keeps prompts small: lock entries, not raw source.
Everything sent is logged at debug level — auditable by design.
"""

from __future__ import annotations

import json
import logging
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from impact_agent.config import ProjectConfig
from impact_agent.diff.engine import Change
from impact_agent.gitio import diff_for_file
from impact_agent.linker.matcher import Impact

logger = logging.getLogger(__name__)

_MAX_CONSUMERS = 10
_CHAR_BUDGET = 24_000  # ~6k tokens at the chars/4 heuristic
_DIFF_MAX_LINES = 200


def is_redacted(path: str, config: ProjectConfig) -> bool:
    """True if a file path matches any configured redact glob — never sent to AI."""
    return any(fnmatch(path, pattern) for pattern in config.ai.redact_paths)


def assemble_change_context(
    change: Change,
    impacts: list[Impact],
    local_lock_entry: dict[str, Any] | None,
) -> str:
    """JSON context for the remediation advisor: change + lock entries, no source."""
    consumer_blocks: list[dict[str, Any]] = []
    for impact in impacts[:_MAX_CONSUMERS]:
        consumer_blocks.append(
            {
                "repo": impact.repo,
                "matched_by": impact.matched_by,
                "risk": impact.risk,
                "consumer_files": impact.consumer_files,
            }
        )
    if len(impacts) > _MAX_CONSUMERS:
        consumer_blocks.append({"note": f"+{len(impacts) - _MAX_CONSUMERS} more consumers"})

    payload = {
        "change": change.model_dump(exclude={"annotations"}),
        "contract": local_lock_entry,
        "consumers": consumer_blocks,
    }
    text = json.dumps(payload, indent=2, sort_keys=True)
    if len(text) > _CHAR_BUDGET:
        text = text[:_CHAR_BUDGET] + "\n... (context truncated)"
    logger.debug("AI advisor context for %s:\n%s", change.contract_id, text)
    return text


def assemble_rename_context(
    repo_root: Path,
    config: ProjectConfig,
    change: Change,
    contract_file: str | None,
) -> str | None:
    """Diff-hunk context for rename confirmation. Only the changed file's diff,
    truncated to 200 lines; redacted files are never sent."""
    if not contract_file:
        return None
    if is_redacted(contract_file, config):
        logger.debug("Rename context for %s redacted by config", change.contract_id)
        return None

    hunk = diff_for_file(repo_root, contract_file, max_lines=_DIFF_MAX_LINES)
    if hunk is None:
        return None

    payload = {
        "old_property": change.old,
        "new_property": change.new,
        "contract_id": change.contract_id,
        "diff": hunk,
    }
    text = json.dumps(payload, indent=2)
    if len(text) > _CHAR_BUDGET:
        text = text[:_CHAR_BUDGET] + "\n... (context truncated)"
    logger.debug("AI rename context for %s:\n%s", change.contract_id, text)
    return text
