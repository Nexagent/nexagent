"""AI rename confirmation: annotates PROBABLE_RENAME changes; severity unchanged."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from impact_agent.ai.context import assemble_rename_context
from impact_agent.ai.prompts import RENAME_SYSTEM_PROMPT
from impact_agent.ai.provider import AIProvider
from impact_agent.config import ProjectConfig
from impact_agent.diff.engine import Change, ChangeKind

logger = logging.getLogger(__name__)

_MAX_TOKENS = 400


class RenameCheck(BaseModel):
    is_rename: bool
    rationale: str
    confidence: Literal["high", "medium", "low"] = "low"


def _parse(raw: str) -> RenameCheck | None:
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
    try:
        return RenameCheck.model_validate(json.loads(text))
    except (json.JSONDecodeError, ValidationError):
        return None


def confirm_renames(
    repo_root: Path,
    config: ProjectConfig,
    changes: list[Change],
    provider: AIProvider,
) -> None:
    """Attach `annotations["ai_rename"]` to each PROBABLE_RENAME change in place."""
    from impact_agent.snapshot.reader import read_lock

    local_lock = read_lock(repo_root, config) or {}
    lock_contracts: dict[str, Any] = local_lock.get("contracts") or {}

    for change in changes:
        if change.kind != ChangeKind.PROBABLE_RENAME:
            continue
        entry = lock_contracts.get(change.contract_id) or lock_contracts.get(change.new or "")
        contract_file = entry.get("file") if isinstance(entry, dict) else None
        context = assemble_rename_context(repo_root, config, change, contract_file)
        if context is None:
            continue
        try:
            raw = provider.complete(RENAME_SYSTEM_PROMPT, context, _MAX_TOKENS)
        except Exception as exc:  # noqa: BLE001 - advisory only, degrade silently
            logger.warning("AI rename check failed for %s: %s", change.contract_id, exc)
            continue
        check = _parse(raw)
        if check is not None:
            change.annotations["ai_rename"] = check.model_dump()
