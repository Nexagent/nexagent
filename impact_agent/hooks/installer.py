"""Pre-commit hook installer and uninstaller."""

from __future__ import annotations

from pathlib import Path

import git

_BLOCK_START = "# >>> impact-agent >>>"
_BLOCK_END = "# <<< impact-agent <<<"
_HOOK_BODY = """\
# >>> impact-agent >>>
impact-agent update --quiet
impact_agent_rc=$?
if git diff --quiet .impact-agent/contracts/; then
  :
else
  git add .impact-agent/contracts/
fi
# update exits 2 only for breaking changes under fail_on=breaking;
# block the commit in that case (bypass consciously with --no-verify).
if [ "$impact_agent_rc" -eq 2 ]; then
  echo "impact-agent: breaking contract changes; commit blocked (--no-verify to override)." >&2
  exit 1
fi
# <<< impact-agent <<<
"""


def _hooks_dir(repo_root: Path) -> Path:
    """Return the hooks directory, respecting core.hooksPath if set."""
    try:
        repo = git.Repo(repo_root, search_parent_directories=True)
        hooks_path = repo.config_reader().get_value("core", "hooksPath", None)
        if hooks_path:
            p = Path(str(hooks_path))
            return p if p.is_absolute() else repo_root / p
        return Path(repo.git_dir) / "hooks"
    except Exception:
        return repo_root / ".git" / "hooks"


def install_hooks(repo_root: Path) -> Path:
    """Install the impact-agent block into the pre-commit hook. Idempotent."""
    hooks_dir = _hooks_dir(repo_root)
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_file = hooks_dir / "pre-commit"

    if hook_file.exists():
        content = hook_file.read_text(encoding="utf-8")
        if _BLOCK_START in content:
            return hook_file  # already installed
        # Append block
        sep = "" if content.endswith("\n") else "\n"
        hook_file.write_text(content + sep + _HOOK_BODY, encoding="utf-8")
    else:
        hook_file.write_text("#!/bin/sh\n" + _HOOK_BODY, encoding="utf-8")

    hook_file.chmod(0o755)
    return hook_file


def uninstall_hooks(repo_root: Path) -> bool:
    """Remove only the impact-agent block from the pre-commit hook. Returns True if removed."""
    hooks_dir = _hooks_dir(repo_root)
    hook_file = hooks_dir / "pre-commit"

    if not hook_file.exists():
        return False

    content = hook_file.read_text(encoding="utf-8")
    if _BLOCK_START not in content:
        return False

    lines = content.splitlines(keepends=True)
    result: list[str] = []
    inside_block = False
    for line in lines:
        if line.rstrip() == _BLOCK_START:
            inside_block = True
            continue
        if line.rstrip() == _BLOCK_END:
            inside_block = False
            continue
        if not inside_block:
            result.append(line)

    hook_file.write_text("".join(result), encoding="utf-8")
    return True
