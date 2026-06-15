"""Benchmark: synthetic repo generation + scan/update timing.

Usage: python scripts/bench.py [n_files]
Target (Phase 6): incremental update < 2s on 2,000 contract files / 5-file change.
Run in CI as a non-blocking job; prints timings for regression visibility.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from impact_agent.config import ProjectConfig, ProjectInfo, Settings  # noqa: E402
from impact_agent.extractor.csharp import CSharpExtractor  # noqa: E402
from impact_agent.snapshot.scanner import scan_repo  # noqa: E402
from impact_agent.snapshot.writer import write_snapshot  # noqa: E402

DTO_TEMPLATE = """\
namespace Bench.Contracts.Group{group};

public class BenchDto{index}
{{
    public Guid Id {{ get; set; }}
    public string Name{index} {{ get; set; }} = string.Empty;
    public decimal Amount {{ get; set; }}
    public string? Notes {{ get; set; }}
    public DateTime CreatedAt {{ get; set; }}
}}
"""


def generate_repo(root: Path, n_files: int) -> None:
    for i in range(n_files):
        group = i % 50
        dto_dir = root / "src" / f"Module{group}" / "Dtos"
        dto_dir.mkdir(parents=True, exist_ok=True)
        (dto_dir / f"BenchDto{i}.cs").write_text(
            DTO_TEMPLATE.format(group=group, index=i), encoding="utf-8"
        )


def main() -> None:
    n_files = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
    root = Path(tempfile.mkdtemp(prefix="impact-bench-"))
    config = ProjectConfig(
        project=ProjectInfo(name="BenchService", contract_sources=["src/**/Dtos/**/*.cs"]),
        settings=Settings(),
    )
    try:
        print(f"Generating {n_files} contract files...")
        generate_repo(root, n_files)

        t0 = time.perf_counter()
        contracts = scan_repo(root, config)
        t_scan = time.perf_counter() - t0
        print(f"Full scan:          {t_scan:6.2f}s  ({len(contracts)} contracts)")

        t0 = time.perf_counter()
        write_snapshot(root, config, contracts, "bench01")
        t_write = time.perf_counter() - t0
        print(f"Snapshot write:     {t_write:6.2f}s")

        # Simulate the incremental path: re-extract 5 changed files only
        extractor = CSharpExtractor()
        changed = [root / "src" / "Module0" / "Dtos" / f"BenchDto{i * 50}.cs" for i in range(5)]
        t0 = time.perf_counter()
        for path in changed:
            rel = path.relative_to(root).as_posix()
            extractor.extract_file(root, rel, path.read_bytes())
        write_snapshot(root, config, contracts, "bench02")
        t_update = time.perf_counter() - t0
        status = "OK" if t_update < 2.0 else "OVER TARGET (2s)"
        print(f"Incremental update: {t_update:6.2f}s  [{status}]")
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
