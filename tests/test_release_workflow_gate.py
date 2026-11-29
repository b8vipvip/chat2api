from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_release_gate_does_not_treat_superseded_validation_as_code_failure():
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")

    assert "completed:failure|completed:timed_out|completed:startup_failure" in workflow
    assert 'is_validation_failure "$ci_latest"' in workflow
    assert 'is_validation_failure "$smoke_latest"' in workflow
    assert 'completed:* && "$ci_latest" != "completed:success"' not in workflow
    assert 'completed:* && "$smoke_latest" != "completed:success"' not in workflow


def test_existing_release_must_resolve_to_validated_source():
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    check = workflow.split("- name: Check whether release already exists", 1)[1].split("- name: Create GitHub Release", 1)[0]
    assert 'repos/$GITHUB_REPOSITORY/commits/$TAG' in check
    assert '[[ "$released_sha" != "$SOURCE_SHA" ]]' in check
    assert check.index("exit 1") < check.index('echo "exists=true"')


def test_bare_release_tag_is_fenced_before_publication():
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert 'git show-ref --verify --quiet "refs/tags/$TAG"' in workflow
    assert 'git rev-parse "refs/tags/$TAG^{commit}"' in workflow
    assert '[[ "$tag_sha" != "$SOURCE_SHA" ]]' in workflow
    assert 'git push origin "$SOURCE_SHA:refs/tags/$TAG"' in workflow
    assert "--verify-tag" in workflow
