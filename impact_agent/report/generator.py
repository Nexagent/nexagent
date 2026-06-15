"""Markdown impact report generation."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from impact_agent.config import ProjectConfig
from impact_agent.diff.engine import Change, Severity
from impact_agent.graph.propagate import TransitiveImpact
from impact_agent.linker.matcher import Impact
from impact_agent.models import ContractKind
from impact_agent.report.suggestions import suggest_action, suggest_validation

_TEMPLATES_DIR = Path(__file__).parent.parent / "templates"

_SEVERITY_BADGE = {
    Severity.BREAKING: "🔴 BREAKING",
    Severity.WARNING: "🟡 WARNING",
    Severity.INFO: "ℹ️ INFO",
}


@dataclass
class ChangeGroup:
    badge: str
    change: Change
    impacts: list[Impact] = field(default_factory=list)
    validation: list[str] = field(default_factory=list)
    actions: dict[str, str] = field(default_factory=dict)  # impact key -> suggested action
    mermaid: str | None = None
    no_consumers_note: bool = False
    ai_advice: Any = None  # Phase 5: Advice | None


def build_change_groups(
    changes: list[Change],
    impacts: list[Impact],
    contract_kinds: dict[str, ContractKind],
    mermaid_by_contract: dict[str, str] | None = None,
) -> list[ChangeGroup]:
    """Group impacts by change, attach suggestions and optional Mermaid diagrams."""
    groups: list[ChangeGroup] = []
    order = {Severity.BREAKING: 0, Severity.WARNING: 1, Severity.INFO: 2}

    for change in sorted(changes, key=lambda c: (order[c.severity], c.contract_id, c.detail)):
        ckind = contract_kinds.get(change.contract_id)
        group = ChangeGroup(
            badge=_SEVERITY_BADGE[change.severity],
            change=change,
            impacts=[i for i in impacts if i.change == change],
            validation=suggest_validation(change.kind, ckind),
        )
        for impact in group.impacts:
            group.actions[f"{impact.repo}:{impact.consumed_id}"] = suggest_action(
                change.kind, ckind
            )
        if change.severity == Severity.BREAKING and not group.impacts:
            group.no_consumers_note = True
        if mermaid_by_contract and change.severity == Severity.BREAKING:
            group.mermaid = mermaid_by_contract.get(change.contract_id)
        groups.append(group)

    return groups


def generate_report(
    project_name: str,
    baseline: str,
    groups: list[ChangeGroup],
    transitive: list[TransitiveImpact],
    not_analyzed: list[tuple[str, str]],
    repos_checked: int,
    *,
    generated_at: str | None = None,
    ai_model: str | None = None,
) -> str:
    """Render the markdown impact report."""
    env = Environment(
        loader=FileSystemLoader(str(_TEMPLATES_DIR)),
        autoescape=select_autoescape([]),
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    template = env.get_template("impact-report.md.j2")
    ts = generated_at or datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")

    n_changes = len(groups)
    return template.render(
        project_name=project_name,
        generated_at=ts,
        baseline=baseline,
        n_changes=n_changes,
        repos_checked=repos_checked,
        groups=groups,
        transitive=[t for t in transitive if t.depth >= 2],
        not_analyzed=not_analyzed,
        ai_model=ai_model,
    )


def report_path(repo_root: Path, config: ProjectConfig, now: datetime | None = None) -> Path:
    now = now or datetime.now(UTC)
    name = f"impact-{now.strftime('%Y-%m-%d-%H%M%S')}.md"
    return repo_root / config.settings.report_dir / name
