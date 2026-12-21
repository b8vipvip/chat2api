from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github"))

from gptauto.release_proof import extract_release_tag, is_superseded_release_pr, release_covers_merge

TITLE = "Superseded: release v0.22.373 already published"
BODY = ("The version-contract bump and remaining legacy test assertions were merged "
        "through #1111, and the validated v0.22.373 GitHub Release has already been published.")


def test_extracts_exact_published_release_from_superseded_pr():
    assert is_superseded_release_pr(TITLE, BODY)
    assert extract_release_tag(TITLE, BODY) == "v0.22.373"


def test_does_not_infer_superseded_release_from_unrelated_version_mentions():
    assert not is_superseded_release_pr("Fix release parser", "This PR replaces an older implementation.")


def test_published_ancestor_tag_only_covers_explicitly_superseded_pr():
    args = ("df96df", "05d0500", "9bbd9aa", "ahead", "behind", "ahead", "ahead")
    assert release_covers_merge(*args, superseded=True)
    assert not release_covers_merge(*args, superseded=False)


def test_published_descendant_tag_covers_merge_when_both_are_on_main():
    args = ("9bbd9aa", "05d0500", "9bbd9aa", "behind", "ahead", "identical", "ahead")
    assert release_covers_merge(*args, superseded=False)


def test_release_proof_requires_merge_and_tag_to_be_reachable_from_main():
    args = ("df96df", "05d0500", "9bbd9aa", "ahead", "behind", "ahead", "behind")
    assert not release_covers_merge(*args, superseded=True)


def test_reconcile_passes_all_release_ancestry_results_to_the_superseded_proof_helper():
    workflow = (ROOT / ".github" / "workflows" / "gptauto-reconcile.yml").read_text(encoding="utf-8")
    assert 'release_covers_merge(*sys.argv[1:8], superseded=sys.argv[8] == "true")' in workflow
    assert 'release_covers_merge(*sys.argv[1:7]' not in workflow
    assert workflow.count('read -r release_id release_tag release_sha <<<"$proof"') == 1
    assert "release_source_sha" not in workflow

def test_reconcile_fallback_checks_published_release_metadata_strictly():
    import json
    import subprocess

    workflow = (ROOT / ".github" / "workflows" / "gptauto-reconcile.yml").read_text(encoding="utf-8")
    lines = [line.strip() for line in workflow.splitlines()]
    gate_start = next(i for i, line in enumerate(lines) if line.startswith('draft="$(jq '))
    gate = "\n".join(lines[gate_start:gate_start + 3])
    published = "2026-12-21T04:19:18Z"
    for fields, expected in [
        ({"draft": False, "published_at": published}, True),
        ({"draft": True, "published_at": published}, False),
        ({"published_at": published}, False),
        ({"draft": None, "published_at": published}, False),
        ({"draft": "false", "published_at": published}, False),
        ({"draft": False, "published_at": None}, False),
        ({"draft": False, "published_at": ""}, False),
    ]:
        result = subprocess.run(
            ["bash", "-c", 'set -e\\ncheck() {\\n' + gate + '\\n}\\nrelease_json="$1"\\ncheck',
             "reconcile-release-test", json.dumps(fields)],
            capture_output=True,
            text=True,
        )
        assert (result.returncode == 0) is expected, (fields, result.stderr)

