#!/usr/bin/env python3
"""Collect the complete pytest suite and create deterministic, balanced file shards."""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections import defaultdict
from pathlib import Path


def assign_test_files_to_shards(
    file_counts: dict[str, int], shard_count: int
) -> tuple[list[list[str]], list[int]]:
    """Assign whole test modules using deterministic largest-first balancing."""
    if shard_count < 1:
        raise ValueError("shard_count must be at least 1")
    if not file_counts:
        raise ValueError("file_counts must not be empty")
    if any(count < 1 for count in file_counts.values()):
        raise ValueError("each test file must contain at least one collected test")

    shards: list[list[str]] = [[] for _ in range(shard_count)]
    loads = [0] * shard_count
    for path, count in sorted(file_counts.items(), key=lambda item: (-item[1], item[0])):
        target = min(range(shard_count), key=lambda index: (loads[index], index))
        shards[target].append(path)
        loads[target] += count
    return [sorted(paths) for paths in shards], loads


def collect_test_file_counts(root: Path) -> dict[str, int]:
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q"],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )
    if completed.returncode:
        sys.stderr.write(completed.stdout)
        sys.stderr.write(completed.stderr)
        raise RuntimeError(
            f"pytest collection failed with exit code {completed.returncode}"
        )

    counts: dict[str, int] = defaultdict(int)
    for line in completed.stdout.splitlines():
        node_id = line.strip()
        if node_id.startswith("tests/") and "::" in node_id:
            path = node_id.split("::", 1)[0]
            counts[path] += 1
    if not counts:
        sys.stderr.write(completed.stdout[-12000:])
        raise RuntimeError("pytest collection returned no tests under tests/")
    return dict(counts)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--shards", type=int, default=8)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.shards < 1:
        parser.error("--shards must be at least 1")

    root = Path(__file__).resolve().parents[1]
    file_counts = collect_test_file_counts(root)
    shards, loads = assign_test_files_to_shards(file_counts, args.shards)
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    for index, paths in enumerate(shards):
        if not paths:
            raise RuntimeError(f"shard {index} is empty; reduce --shards")
        target = output_dir / f"shard-{index}.txt"
        target.write_text("\n".join(paths) + "\n", encoding="utf-8")

    total = sum(loads)
    print(
        f"Collected {total} tests across {len(file_counts)} Python test files; "
        f"assigned every file exactly once to {args.shards} shards."
    )
    for index, (paths, load) in enumerate(zip(shards, loads)):
        print(
            f"shard {index}: {load} tests in {len(paths)} files "
            f"({load / total:.1%} of collected tests)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
