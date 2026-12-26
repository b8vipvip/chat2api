"""Release publication is idempotent for immutable, exact-source manifests."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from chat2api_release_state import classify_releases, manifest_hash

SHA = "a" * 40
TAG = "v0.22.416"
REPO = "b8vipvip/chat2api"


def manifest():
    images = {}
    for name, suffix, digest in (("chat2api", "", "1" * 64),
                                 ("video-renderer", "-video-renderer", "2" * 64)):
        digest = "sha256:" + digest
        images[name] = {"digest": digest, "reference": f"ghcr.io/{REPO}{suffix}@{digest}"}
    return {"repository": REPO, "source_commit": SHA, "release": TAG,
            "platform": "linux/amd64", "images": images}


def encoded(value=None):
    return json.dumps(manifest() if value is None else value).encode()


def release(*, draft=False, raw=None):
    raw = encoded() if raw is None else raw
    return {"id": 17, "tag_name": TAG, "draft": draft, "prerelease": False,
            "published_at": None if draft else "2026-12-26T06:00:00Z",
            "assets": [{"id": 123, "name": "images.json", "state": "uploaded",
                        "size": len(raw), "digest": "sha256:" + hashlib.sha256(raw).hexdigest()}]}


@pytest.mark.parametrize("draft,action", [(False, "reuse"), (True, "resume")])
def test_complete_exact_manifest_is_reusable_without_rebuild(draft, action):
    raw = encoded()
    plan = classify_releases([[release(draft=draft)]], TAG)
    assert plan["action"] == action
    assert plan["asset_id"] == 123
    assert manifest_hash(raw, SHA, TAG, plan) == "sha256:" + hashlib.sha256(raw).hexdigest()


def test_genuinely_absent_tag_only_is_new_release():
    assert classify_releases([[]], TAG) == {"action": "create"}
    other = {**release(), "tag_name": "v0.22.415"}
    assert classify_releases([[other], []], TAG) == {"action": "create"}


@pytest.mark.parametrize("bad_kind", ["duplicate_release", "missing_asset", "duplicate_asset",
                                    "partial_upload", "prerelease", "bad_digest", "bad_draft",
                                    "no_publication", "bad_api_response", "bad_id"])
def test_inconsistent_release_fails_closed(bad_kind):
    value = release()
    pages = [[value]]
    if bad_kind == "duplicate_release":
        pages.append([value])
    elif bad_kind == "missing_asset":
        value["assets"] = []
    elif bad_kind == "duplicate_asset":
        value["assets"] *= 2
    elif bad_kind == "partial_upload":
        value["assets"][0]["state"] = "new"
    elif bad_kind == "prerelease":
        value["prerelease"] = True
    elif bad_kind == "bad_digest":
        value["assets"][0]["digest"] = "sha256:invalid"
    elif bad_kind == "bad_draft":
        value["draft"] = True
    elif bad_kind == "no_publication":
        value["published_at"] = None
    elif bad_kind == "bad_api_response":
        pages = [{"message": "rate limit"}]
    else:
        value["id"] = True
    with pytest.raises(ValueError):
        classify_releases(pages, TAG)


@pytest.mark.parametrize("bad_kind", ["wrong_source", "wrong_release", "wrong_ref",
                                    "missing_renderer", "duplicate_key", "unknown_key",
                                    "invalid_json", "wrong_size", "wrong_digest"])
def test_invalid_or_replaced_manifest_never_proves_release(bad_kind):
    value = manifest()
    if bad_kind == "wrong_source":
        value["source_commit"] = "b" * 40
    elif bad_kind == "wrong_release":
        value["release"] = "v0.22.415"
    elif bad_kind == "wrong_ref":
        value["images"]["chat2api"]["reference"] = "ghcr.io/other/image@" + value["images"]["chat2api"]["digest"]
    elif bad_kind == "missing_renderer":
        del value["images"]["video-renderer"]
    elif bad_kind == "unknown_key":
        value["images"]["chat2api"]["extra"] = "bad"
    raw = encoded(value)
    if bad_kind == "duplicate_key":
        raw = raw.replace(b'{"repository":', b'{"source_commit":"evil","repository":', 1)
    elif bad_kind == "invalid_json":
        raw = b"not JSON"
    plan = classify_releases([[release(raw=raw)]], TAG)
    if bad_kind == "wrong_size":
        plan["asset_size"] += 1
    elif bad_kind == "wrong_digest":
        plan["asset_digest"] = "sha256:" + "f" * 64
    with pytest.raises(ValueError):
        manifest_hash(raw, SHA, TAG, plan)


def workflow_steps():
    return yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text())["jobs"]["release"]["steps"]


def test_release_concurrency_and_only_absent_state_can_publish_new_images():
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text())
    assert workflow["concurrency"] == {"group": "chat2api-release-validated", "cancel-in-progress": False}
    steps = {step["name"]: step for step in workflow_steps()}
    mutations = ("Set up Docker Buildx", "Log in to GHCR",
                 "Build and publish validated chat2api image", "Build and publish validated video-renderer image",
                 "Prepare immutable image digest manifest", "Create GitHub Release draft with immutable asset")
    for name in mutations:
        guard = steps[name]["if"]
        assert "steps.gate.outputs.ready == 'true'" in guard
        assert "steps.candidate.outputs.superseded != 'true'" in guard
        assert "steps.existing.outputs.action == 'create'" in guard
    draft = steps["Create GitHub Release draft with immutable asset"]["run"]
    assert '--draft' in draft and 'images.json' in draft
    publish = steps["Verify and publish complete immutable draft"]
    assert "steps.existing.outputs.action == 'create' || steps.existing.outputs.action == 'resume'" in publish["if"]
    assert "steps.gate.outputs.ready == 'true'" in publish["if"]
    assert "--clobber" not in (ROOT / ".github" / "workflows" / "release.yml").read_text()


FAKE_GH = r'''
git() {
  case "$*" in
    "show-ref --verify --quiet "*) return 1 ;;
    *) echo "Unexpected git: $*" >&2; return 91 ;;
  esac
}
gh() {
  case "$*" in
    *"/releases?per_page=100"*) [[ -z "${FAKE_API_ERROR:-}" ]] || return 1; printf '%s\n' "$FAKE_RELEASES" ;;
    *"/commits/$TAG"*) printf '%s\n' "$FAKE_TAG_SHA" ;;
    *"releases/assets/123"*) printf '%s' "$FAKE_ASSET" ;;
    *"--method PATCH"*)
      printf 'PATCH_RELEASE\n' >&2
      printf '{"id":17,"tag_name":"%s","draft":false,"prerelease":false,"published_at":"2026-12-26T06:00:00Z"}\n' "$TAG"
      ;;
    *"/releases/17"*)
      if [[ -n "${FAKE_RECHECK:-}" ]]; then printf '%s\n' "$FAKE_RECHECK";
      else jq -c '.[][] | select(.id == 17)' <<<"$FAKE_RELEASES"; fi
      ;;
    *) echo "Unexpected gh: $*" >&2; return 92 ;;
  esac
}
'''


def execute_step(tmp_path, step_name, pages, *, raw=None, tag_sha=SHA, **extra):
    steps = {step["name"]: step for step in workflow_steps()}
    output = tmp_path / "github-output"
    output.write_text("")
    env = {**os.environ, "GITHUB_REPOSITORY": REPO, "TAG": TAG, "SOURCE_SHA": SHA,
           "FAKE_RELEASES": json.dumps(pages), "FAKE_TAG_SHA": tag_sha,
           "FAKE_ASSET": (encoded() if raw is None else raw).decode(), "GITHUB_OUTPUT": str(output),
           **extra}
    result = subprocess.run(["bash", "-c", FAKE_GH + "\n" + steps[step_name]["run"]],
                            cwd=ROOT, env=env, capture_output=True, text=True, timeout=15)
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
    return result, outputs


def test_sequential_duplicate_event_reuses_published_asset_and_draft_resume_only_patches(tmp_path):
    preflight = "Check whether release already exists"
    publish = "Verify and publish complete immutable draft"
    first, initial = execute_step(tmp_path, preflight, [[]])
    assert first.returncode == 0 and initial["action"] == "create"
    raw = encoded()
    draft = release(draft=True, raw=raw)
    resume, plan = execute_step(tmp_path, preflight, [[draft]])
    assert resume.returncode == 0 and plan["action"] == "resume"
    success, _ = execute_step(tmp_path, publish, [[draft]], ACTION="resume",
                              EXPECTED_RELEASE_ID=plan["release-id"], EXPECTED_ASSET_ID=plan["asset-id"],
                              EXISTING_MANIFEST_SHA=plan["manifest-sha"])
    assert success.returncode == 0, success.stderr
    assert success.stderr.count("PATCH_RELEASE") == 1
    published = release(raw=raw)
    duplicate, reused = execute_step(tmp_path, preflight, [[published]])
    assert duplicate.returncode == 0 and reused["action"] == "reuse"
    assert reused["manifest-sha"] == plan["manifest-sha"]
    assert reused["asset-id"] == plan["asset-id"]
    assert "PATCH_RELEASE" not in duplicate.stderr


def test_existing_tag_source_conflict_and_changed_draft_asset_fail_before_patch(tmp_path):
    preflight = "Check whether release already exists"
    publish = "Verify and publish complete immutable draft"
    conflict, _ = execute_step(tmp_path, preflight, [[release()]], tag_sha="b" * 40)
    assert conflict.returncode != 0 and "PATCH_RELEASE" not in conflict.stderr
    draft = release(draft=True)
    result, _ = execute_step(tmp_path, publish, [[draft]], ACTION="resume",
                             EXPECTED_RELEASE_ID="17", EXPECTED_ASSET_ID="999",
                             EXISTING_MANIFEST_SHA="sha256:" + "f" * 64)
    assert result.returncode != 0 and "PATCH_RELEASE" not in result.stderr


def test_api_failure_is_not_absent_and_recheck_detects_replaced_asset(tmp_path):
    preflight = "Check whether release already exists"
    failed, outputs = execute_step(tmp_path, preflight, [[]], FAKE_API_ERROR="yes")
    assert failed.returncode != 0 and "action" not in outputs
    published = release()
    replacement = release()
    replacement["assets"][0]["id"] = 456
    changed, _ = execute_step(tmp_path, preflight, [[published]], FAKE_RECHECK=json.dumps(replacement))
    assert changed.returncode != 0 and "PATCH_RELEASE" not in changed.stderr


def test_new_draft_only_publishes_exact_generated_manifest(tmp_path):
    raw = encoded()
    draft = release(draft=True, raw=raw)
    publish = "Verify and publish complete immutable draft"
    expected = "sha256:" + hashlib.sha256(raw).hexdigest()
    success, _ = execute_step(tmp_path, publish, [[draft]], ACTION="create", CREATED_MANIFEST_SHA=expected)
    assert success.returncode == 0, success.stderr
    assert success.stderr.count("PATCH_RELEASE") == 1
    changed, _ = execute_step(tmp_path, publish, [[draft]], ACTION="create",
                              CREATED_MANIFEST_SHA="sha256:" + "f" * 64)
    assert changed.returncode != 0 and "PATCH_RELEASE" not in changed.stderr
    replacement = release(draft=True, raw=raw)
    replacement["assets"][0]["id"] = 456
    race, _ = execute_step(tmp_path, publish, [[draft]], ACTION="create",
                           CREATED_MANIFEST_SHA=expected, FAKE_RECHECK=json.dumps(replacement))
    assert race.returncode != 0 and "PATCH_RELEASE" not in race.stderr
