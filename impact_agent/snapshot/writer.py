"""Snapshot writer: produce contracts.lock.json and api-contracts.md atomically.

Both artifacts are rendered from the same in-memory objects in the same call so
they can never drift apart.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from impact_agent import __version__ as _TOOL_VERSION
from impact_agent.config import ProjectConfig
from impact_agent.models import Contract
from impact_agent.schema.migrations import CURRENT_LOCK_VERSION

_TEMPLATES_DIR = Path(__file__).parent.parent / "templates"
_STALE_LOCK_SECONDS = 600  # 10 minutes


@dataclass
class SnapshotPaths:
    lock: Path
    markdown: Path


class SnapshotLockedError(Exception):
    """Raised when another impact-agent process holds the snapshot lock."""


@contextmanager
def snapshot_lock(repo_root: Path) -> Iterator[None]:
    """Advisory lock preventing hook + manual runs racing on snapshot writes.

    A stale lock (> 10 min) is broken with a warning.
    """
    lock_dir = repo_root / ".impact-agent"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_file = lock_dir / ".lock"

    try:
        fd = os.open(lock_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            age = time.time() - lock_file.stat().st_mtime
        except OSError:
            age = 0.0
        if age > _STALE_LOCK_SECONDS:
            import sys

            print(
                f"Warning: breaking stale impact-agent lock ({int(age)}s old).",
                file=sys.stderr,
            )
            try:
                lock_file.unlink()
            except OSError:
                pass
            fd = os.open(lock_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        else:
            raise SnapshotLockedError(
                "Another impact-agent run is in progress "
                f"(lock file: {lock_file}). Retry shortly."
            ) from None

    try:
        os.write(fd, str(os.getpid()).encode("ascii"))
        os.close(fd)
        yield
    finally:
        try:
            lock_file.unlink()
        except OSError:
            pass


def _atomic_write(path: Path, content: str) -> None:
    """Write via temp file + os.replace so readers never see a partial file."""
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def render_snapshot(
    config: ProjectConfig,
    contracts: list[Contract],
    commit: str | None,
    *,
    generated_at: str | None = None,
    dirty: bool = False,
) -> tuple[str, str]:
    """Render (lock_json_text, markdown_text) from the same in-memory objects."""
    ts = generated_at or datetime.now(UTC).isoformat(timespec="seconds")

    contracts_dict: dict[str, object] = {}
    for c in sorted(contracts, key=lambda x: x.id):
        contracts_dict[c.id] = json.loads(c.model_dump_json())

    # Publish consumption declarations so provider repos can discover their
    # consumers by reading this lock file alone.
    consumes_block = [
        {"from": decl.from_repo, "contracts": sorted(decl.contracts), "via": decl.via}
        for decl in sorted(config.consumes, key=lambda d: d.from_repo)
    ]

    lock_data: dict[str, object] = {
        "version": CURRENT_LOCK_VERSION,
        # generated_at is excluded from diff/equality logic; keep for human reference
        "generated_at": ts,
        "commit": commit,
        "tool_version": _TOOL_VERSION,
        "consumes": consumes_block,
        "contracts": contracts_dict,
    }
    if dirty:
        # HEAD is recorded but the working tree had uncommitted changes; the
        # next clean commit corrects it.
        lock_data["dirty"] = True

    lock_text = json.dumps(lock_data, indent=2, sort_keys=True) + "\n"

    env = Environment(
        loader=FileSystemLoader(str(_TEMPLATES_DIR)),
        autoescape=select_autoescape([]),
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    template = env.get_template("api-contracts.md.j2")
    md_text = template.render(
        project_name=config.project.name,
        tool_version=_TOOL_VERSION,
        commit=commit or "null",
        contracts=[c.model_dump() for c in contracts],
        consumes=consumes_block,
    )
    return lock_text, md_text


def write_snapshot(
    repo_root: Path,
    config: ProjectConfig,
    contracts: list[Contract],
    commit: str | None,
    *,
    generated_at: str | None = None,
    dirty: bool = False,
) -> SnapshotPaths:
    """Write contracts.lock.json and api-contracts.md from the same in-memory objects."""
    snapshot_dir = repo_root / config.settings.snapshot_dir
    snapshot_dir.mkdir(parents=True, exist_ok=True)

    lock_path = snapshot_dir / "contracts.lock.json"
    md_path = snapshot_dir / "api-contracts.md"

    lock_text, md_text = render_snapshot(
        config, contracts, commit, generated_at=generated_at, dirty=dirty
    )

    _atomic_write(lock_path, lock_text)
    _atomic_write(md_path, md_text)

    return SnapshotPaths(lock=lock_path, markdown=md_path)
