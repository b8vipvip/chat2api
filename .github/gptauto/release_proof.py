"""Resolve published GitHub Releases that contain a merged commit.

A release tag may point directly at a merge commit or at a later commit on the
same history. The latter is common when a release/version commit follows a PR
merge. An older ancestor tag is not proof that the merge shipped.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any


_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")


def _git(repo_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo_path,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def find_release_for_merge(
    releases: list[dict[str, Any]],
    merge_sha: str,
    repo_path: str | Path = ".",
) -> dict[str, Any] | None:
    """Return the nearest published release whose tag contains merge_sha."""
    if not _SHA_RE.fullmatch(str(merge_sha or "")):
        raise ValueError("merge_sha must be a full 40-character commit SHA")
    root = Path(repo_path)
    candidates: list[dict[str, Any]] = []

    for release in releases:
        if not isinstance(release, dict) or release.get("draft") is True:
            continue
        if not release.get("published_at"):
            continue
        tag = str(release.get("tag_name") or "").strip()
        if not tag:
            continue

        resolved = _git(root, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
        if resolved.returncode != 0:
            continue
        release_sha = resolved.stdout.strip()
        if not _SHA_RE.fullmatch(release_sha):
            continue

        ancestor = _git(root, "merge-base", "--is-ancestor", merge_sha, release_sha)
        if ancestor.returncode != 0:
            # Reject tags that are older than, or diverge from, this merge.
            continue

        distance = _git(root, "rev-list", "--count", f"{merge_sha}..{release_sha}")
        if distance.returncode != 0:
            continue
        try:
            ahead_by = int(distance.stdout.strip())
        except ValueError:
            continue

        candidates.append({
            "id": release.get("id"),
            "tag": tag,
            "sha": release_sha,
            "ahead_by": ahead_by,
            "published_at": str(release.get("published_at") or ""),
        })

    if not candidates:
        return None
    nearest_distance = min(item["ahead_by"] for item in candidates)
    nearest = [item for item in candidates if item["ahead_by"] == nearest_distance]
    nearest.sort(key=lambda item: (item["published_at"], str(item["id"])), reverse=True)
    return nearest[0]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--merge-sha", required=True)
    parser.add_argument("--repo-path", default=".")
    args = parser.parse_args()
    try:
        releases = json.load(sys.stdin)
        if not isinstance(releases, list):
            raise ValueError("release API response must be a JSON array")
        result = find_release_for_merge(releases, args.merge_sha, args.repo_path)
    except (ValueError, json.JSONDecodeError) as error:
        print(str(error), file=sys.stderr)
        return 2
    json.dump(result, sys.stdout, separators=(",", ":"))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
