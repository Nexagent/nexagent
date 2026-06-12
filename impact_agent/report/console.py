"""Console summary output for contract change reports."""

from __future__ import annotations

import json
import sys

from impact_agent.diff.engine import Change, Severity

_SEVERITY_ORDER = {Severity.BREAKING: 0, Severity.WARNING: 1, Severity.INFO: 2}
_SEVERITY_LABEL = {
    Severity.BREAKING: "BREAKING",
    Severity.WARNING: "WARNING",
    Severity.INFO: "INFO",
}


def print_changes(
    changes: list[Change],
    since_commit: str | None = None,
    *,
    quiet: bool = False,
    as_json: bool = False,
) -> None:
    """Print a severity-sorted summary of contract changes to stdout."""
    if as_json:
        print(json.dumps([c.model_dump() for c in changes], indent=2))
        return

    if not changes:
        if not quiet:
            print("No contract changes detected.")
        return

    if since_commit and not quiet:
        print(f"\n{len(changes)} contract change(s) since {since_commit}\n")

    sorted_changes = sorted(changes, key=lambda c: (_SEVERITY_ORDER[c.severity], c.contract_id))

    is_tty = sys.stdout.isatty()
    for change in sorted_changes:
        label = _SEVERITY_LABEL[change.severity]
        if is_tty:
            _colors = {"BREAKING": "\033[31m", "WARNING": "\033[33m", "INFO": "\033[32m"}
            color = _colors.get(label, "")
            reset = "\033[0m"
            print(f"  {color}{label:<8}{reset}  {change.detail}")
        else:
            print(f"  {label:<8}  {change.detail}")
