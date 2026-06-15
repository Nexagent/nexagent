"""AI provider abstraction. The `anthropic` package is an optional extra."""

from __future__ import annotations

import os
from typing import Protocol

import typer

from impact_agent.config import ProjectConfig

_API_KEY_ENV = "ANTHROPIC_API_KEY"
_TIMEOUT_S = 30.0


class AIError(Exception):
    """Base class for AI-layer errors."""


class AIDisabledError(AIError):
    """Raised when AI is invoked while disabled."""


class AIProvider(Protocol):
    def complete(self, system: str, user: str, max_tokens: int) -> str: ...


class NullProvider:
    """Default provider when ai.enabled is false."""

    def complete(self, system: str, user: str, max_tokens: int) -> str:
        raise AIDisabledError("AI assistance is disabled (set ai.enabled: true to opt in).")


class AnthropicProvider:
    """Anthropic API provider. API key from ANTHROPIC_API_KEY env only."""

    def __init__(self, model: str) -> None:
        import anthropic  # lazy: base install must not require it

        self._client = anthropic.Anthropic(timeout=_TIMEOUT_S)
        self._model = model

    def complete(self, system: str, user: str, max_tokens: int) -> str:
        response = self._client.messages.create(
            model=self._model,
            system=system,
            max_tokens=max_tokens,
            messages=[{"role": "user", "content": user}],
        )
        parts = [block.text for block in response.content if block.type == "text"]
        return "".join(parts)


def get_provider(config: ProjectConfig) -> AIProvider | None:
    """Build the configured provider, or None (with one warning) when unavailable.

    Degrades to deterministic-only output instead of failing the run.
    """
    if config.ai.provider != "anthropic":
        typer.echo(
            f"Warning: unknown AI provider '{config.ai.provider}'; AI advice skipped.",
            err=True,
        )
        return None
    if not os.environ.get(_API_KEY_ENV):
        typer.echo(
            f"Warning: {_API_KEY_ENV} is not set; AI advice skipped "
            "(deterministic analysis is unaffected).",
            err=True,
        )
        return None
    try:
        return AnthropicProvider(config.ai.model)
    except ImportError:
        typer.echo(
            "Warning: the 'anthropic' package is not installed; AI advice skipped. "
            "Install with: pip install impact-agent[ai]",
            err=True,
        )
        return None
