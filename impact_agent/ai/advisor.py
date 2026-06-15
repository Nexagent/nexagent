"""Remediation advisor: per-breaking-change consumer guidance (advisory only)."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from impact_agent.ai.context import assemble_change_context
from impact_agent.ai.prompts import ADVISOR_SYSTEM_PROMPT
from impact_agent.ai.provider import AIError, AIProvider
from impact_agent.config import ProjectConfig
from impact_agent.diff.engine import Change, Severity
from impact_agent.linker.matcher import Impact

logger = logging.getLogger(__name__)

_MAX_ADVISED_CHANGES = 5
_MAX_TOKENS = 1500
_RISK_ORDER = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}


class ConsumerAction(BaseModel):
    repo: str
    steps: list[str]


class Advice(BaseModel):
    summary: str
    consumer_actions: list[ConsumerAction] = []
    migration_plan: list[str] = []
    test_cases: list[str] = []
    confidence: Literal["high", "medium", "low"] = "low"


def _strip_code_fences(text: str) -> str:
    text = text.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    return match.group(1) if match else text


def parse_advice(raw: str) -> Advice | None:
    try:
        data = json.loads(_strip_code_fences(raw))
        return Advice.model_validate(data)
    except (json.JSONDecodeError, ValidationError):
        return None


def advise(change: Change, impacts: list[Impact], context: str, provider: AIProvider) -> (
    Advice | None
):
    """One advised change; retries once on invalid JSON, then falls back to None."""
    user = f"Contract change context:\n{context}"
    try:
        raw = provider.complete(ADVISOR_SYSTEM_PROMPT, user, _MAX_TOKENS)
    except AIError:
        raise
    except Exception as exc:  # noqa: BLE001 - network/SDK errors degrade silently
        logger.warning("AI advice failed for %s: %s", change.contract_id, exc)
        return None

    advice = parse_advice(raw)
    if advice is not None:
        return advice

    retry_user = user + "\n\nYour previous output was not valid JSON. Output only valid JSON."
    try:
        raw = provider.complete(ADVISOR_SYSTEM_PROMPT, retry_user, _MAX_TOKENS)
    except AIError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("AI advice retry failed for %s: %s", change.contract_id, exc)
        return None

    advice = parse_advice(raw)
    if advice is None:
        logger.warning(
            "AI advice for %s was invalid twice; using static suggestions.", change.contract_id
        )
    return advice


def advise_changes(
    repo_root: Path,
    config: ProjectConfig,
    changes: list[Change],
    impacts: list[Impact],
    provider: AIProvider,
    *,
    ai_all: bool = False,
) -> dict[int, Advice]:
    """Advise breaking changes, highest risk first, capped at 5 unless ai_all."""
    from impact_agent.ai.rename_check import confirm_renames
    from impact_agent.snapshot.reader import read_lock

    confirm_renames(repo_root, config, changes, provider)

    local_lock = read_lock(repo_root, config) or {}
    lock_contracts: dict[str, Any] = local_lock.get("contracts") or {}

    def best_risk(change: Change) -> int:
        risks = [_RISK_ORDER[i.risk] for i in impacts if i.change == change]
        return min(risks) if risks else len(_RISK_ORDER)

    breaking = sorted(
        (c for c in changes if c.severity == Severity.BREAKING),
        key=lambda c: (best_risk(c), c.contract_id),
    )
    if not ai_all:
        breaking = breaking[:_MAX_ADVISED_CHANGES]

    result: dict[int, Advice] = {}
    for change in breaking:
        change_impacts = [i for i in impacts if i.change == change]
        context = assemble_change_context(
            change, change_impacts, lock_contracts.get(change.contract_id)
        )
        advice = advise(change, change_impacts, context, provider)
        if advice is not None:
            result[id(change)] = advice
    return result
