"""Tests for exact and descendant published-release proof."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github"))
from gptauto.release_proof import find_release_for_merge


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, text=True, capture_output=True, check=True
    ).stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / "history.txt").write_text(name + "\n", encoding="utf-8")
    _git(repo, "add", "history.txt")
    _git(repo, "commit", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


def _release(release_id: int, tag: str, published_at: str, *, draft: bool = False):
    return {
        "id": release_id,
        "tag_name": tag,
        "published_at": published_at,
        "draft": draft,
    }


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "tests@example.invalid")
    _git(repo, "config", "user.name", "GPTAuto tests")
    _git(repo, "checkout", "-b", "main")
    return repo


def test_descendant_release_proves_merge_but_older_tag_does_not(tmp_path):
    repo = _repo(tmp_path)
    base = _commit(repo, "base")
    _git(repo, "tag", "v0.22.373")
    merge_sha = _commit(repo, "merged-pr")
    release_sha = _commit(repo, "release-version")
    _git(repo, "tag", "v0.22.374")
    later_sha = _commit(repo, "later-main")
    _git(repo, "tag", "v0.22.375")

    # This release is on a divergent branch and must not prove the merge.
    _git(repo, "checkout", "-b", "unrelated", base)
    _commit(repo, "unrelated-change")
    _git(repo, "tag", "v0.99.0")
    _git(repo, "checkout", "main")

    releases = [
        _release(4, "v0.99.0", "2026-12-14T04:00:00Z"),
        _release(3, "v0.22.375", "2026-12-14T03:00:00Z"),
        _release(2, "v0.22.374", "2026-12-14T02:00:00Z"),
        _release(1, "v0.22.373", "2026-12-14T01:00:00Z"),
    ]
    proof = find_release_for_merge(releases, merge_sha, repo)
    assert proof == {
        "id": 2,
        "tag": "v0.22.374",
        "sha": release_sha,
        "ahead_by": 1,
        "published_at": "2026-12-14T02:00:00Z",
    }
    assert later_sha != release_sha


def test_exact_merge_tag_is_preferred_over_later_descendant(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, "base")
    merge_sha = _commit(repo, "merged-pr")
    _git(repo, "tag", "v1.0.0")
    _commit(repo, "release-version")
    _git(repo, "tag", "v1.0.1")
    releases = [
        _release(2, "v1.0.1", "2026-12-14T02:00:00Z"),
        _release(1, "v1.0.0", "2026-12-14T01:00:00Z"),
    ]
    proof = find_release_for_merge(releases, merge_sha, repo)
    assert proof is not None
    assert proof["id"] == 1
    assert proof["sha"] == merge_sha
    assert proof["ahead_by"] == 0


def test_unpublished_and_draft_releases_are_not_proof(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, "base")
    merge_sha = _commit(repo, "merged-pr")
    _commit(repo, "release-version")
    _git(repo, "tag", "v1.0.0")
    releases = [
        _release(1, "v1.0.0", "", draft=False),
        _release(2, "v1.0.0", "2026-12-14T02:00:00Z", draft=True),
    ]
    assert find_release_for_merge(releases, merge_sha, repo) is None


def test_release_proof_rejects_invalid_merge_sha(tmp_path):
    import pytest

    with pytest.raises(ValueError, match="full 40-character"):
        find_release_for_merge([], "not-a-sha", tmp_path)


def test_reconcile_workflow_binds_release_receipt_to_resolved_tag_commit():
    workflow = (ROOT / ".github" / "workflows" / "gptauto-reconcile.yml").read_text(encoding="utf-8")
    assert "IFS=$'\\t' " + 'read -r release_id release_tag release_sha <<<"$proof"' in workflow
    assert 'head_sha=$release_sha' in workflow
    assert 'release-sha=$release_sha' in workflow
