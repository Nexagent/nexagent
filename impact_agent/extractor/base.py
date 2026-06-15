"""Base extractor interface for language-specific contract extraction."""

from pathlib import Path
from typing import Protocol

from impact_agent.models import Contract


class LanguageExtractor(Protocol):
    """Protocol for language-specific contract extractors."""

    def extract_file(self, repo_root: Path, rel_path: str, source: bytes) -> list[Contract]:
        """
        Extract contracts from a source file.

        Args:
            repo_root: The root directory of the repository
            rel_path: Relative path from repo_root to the source file
            source: Raw bytes of the source file

        Returns:
            List of extracted contracts, empty list on parse failure
        """
        ...
