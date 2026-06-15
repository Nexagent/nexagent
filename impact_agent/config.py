"""Configuration models and loader for impact-agent."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

CONFIG_PATH = ".impact-agent/config.yaml"


def _validate_repo_relative(value: str) -> str:
    """Reject absolute paths and parent-directory escapes in config-supplied dirs."""
    p = Path(value)
    if p.is_absolute() or value.startswith(("/", "\\")):
        raise ValueError(f"must be a relative path inside the repository, got '{value}'")
    if ".." in p.parts:
        raise ValueError(f"must not contain '..' segments, got '{value}'")
    return value


class ConfigNotFoundError(Exception):
    """Raised when .impact-agent/config.yaml is not found."""


class ProjectInfo(BaseModel):
    name: str
    language: str = "csharp"
    contract_sources: list[str] = []


class LinkedRepo(BaseModel):
    name: str
    path: str
    remote: str | None = None
    relationship: Literal["consumer", "provider", "both"] = "consumer"


class ConsumesDecl(BaseModel):
    """A declaration that this repo consumes contracts from another repo."""

    model_config = ConfigDict(populate_by_name=True)

    from_repo: str = Field(alias="from")
    contracts: list[str]
    via: str | None = None  # e.g. "nuget:Payments.Contracts", informational


class AIConfig(BaseModel):
    """Opt-in LLM assistance settings (Phase 5)."""

    enabled: bool = False
    provider: str = "anthropic"
    model: str = "claude-sonnet-4-20250514"
    max_context_files: int = 6
    redact_paths: list[str] = []


class NotificationChannel(BaseModel):
    type: Literal["github_issue", "slack_webhook"]
    labels: list[str] = []
    url_env: str | None = None


class NotificationsConfig(BaseModel):
    on: Literal["merge_breaking"] = "merge_breaking"
    channels: list[NotificationChannel] = []


class Settings(BaseModel):
    snapshot_dir: str = ".impact-agent/contracts"
    report_dir: str = ".impact-agent/reports"
    fail_on: Literal["breaking", "warning", "never"] = "breaking"
    max_depth: int = 3  # transitive impact propagation cap

    @field_validator("snapshot_dir", "report_dir")
    @classmethod
    def _check_repo_relative(cls, value: str) -> str:
        # Security: these dirs come from a user-editable config file; never let
        # them point outside the repository.
        return _validate_repo_relative(value)


class ProjectConfig(BaseModel):
    project: ProjectInfo
    linked_repos: list[LinkedRepo] = []
    consumes: list[ConsumesDecl] = []
    settings: Settings = Settings()
    ai: AIConfig = AIConfig()
    notifications: NotificationsConfig | None = None

    @model_validator(mode="before")
    @classmethod
    def _coerce_flat_consumes(cls, data: Any) -> Any:
        """Backward compat: Phase 1 used a flat `consumes: list[str]` of contract ids."""
        if isinstance(data, dict):
            consumes = data.get("consumes")
            if isinstance(consumes, list) and consumes and all(
                isinstance(item, str) for item in consumes
            ):
                data = dict(data)
                data["consumes"] = [{"from": "*", "contracts": list(consumes)}]
        return data


def load_config(repo_root: Path) -> ProjectConfig:
    """Load project config from .impact-agent/config.yaml."""
    config_file = repo_root / CONFIG_PATH
    if not config_file.exists():
        raise ConfigNotFoundError("Run `impact-agent init` first.")

    raw = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}

    try:
        return ProjectConfig.model_validate(raw)
    except ValidationError as exc:
        # Annotate each error with the YAML field path
        lines = ["Config validation errors in config.yaml:"]
        for err in exc.errors():
            loc = " -> ".join(str(p) for p in err["loc"])
            lines.append(f"  {loc}: {err['msg']}")
        raise ConfigNotFoundError("\n".join(lines)) from exc
