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
observations=0
timeout() {
  [[ "$1" == "--kill-after=5s" && "$2" == "20s" ]] || return 90
  shift 2
  "$@"
}
sleep() {
  [[ "$1" == "3" ]] || return 90
  echo VISIBILITY_SLEEP >&2
}
git() {
  case "$*" in
    "show-ref --verify --quiet "*) return 1 ;;
    "push origin "*) echo PUSH_TAG >&2 ;;
    *) echo "Unexpected git: $*" >&2; return 91 ;;
  esac
}
gh() {
  case "$*" in
    *"/releases?per_page=100"*)
      observations=$((observations + 1))
      echo LIST_OBSERVATION >&2
      [[ -z "${FAKE_API_ERROR:-}" && "${FAKE_API_ERROR_AT:-}" != "$observations" ]] || return 1
      if [[ -n "${FAKE_RELEASE_SEQUENCE:-}" ]]; then
        jq -c --argjson i "$((observations - 1))" '.[([$i, (length - 1)] | min)]' <<<"$FAKE_RELEASE_SEQUENCE"
      else
        printf '%s\n' "$FAKE_RELEASES"
      fi
      ;;
    "release create "*)
      echo CREATE_DRAFT >&2
      [[ -z "${FAKE_CREATE_ERROR:-}" ]] || return 1
      ;;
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


def execute_step(tmp_path, step_name, pages, *, raw=None, tag_sha=SHA, sequence=None, generated_raw=None, **extra):
    steps = {step["name"]: step for step in workflow_steps()}
    output = tmp_path / "github-output"
    output.write_text("")
    manifest_dir = tmp_path / "chat2api-image-manifest"
    manifest_dir.mkdir(exist_ok=True)
    (manifest_dir / "images.json").write_bytes(encoded() if generated_raw is None else generated_raw)
    env = {**os.environ, "GITHUB_REPOSITORY": REPO, "TAG": TAG, "SOURCE_SHA": SHA,
           "FAKE_RELEASES": json.dumps(pages), "FAKE_TAG_SHA": tag_sha,
           "FAKE_ASSET": (encoded() if raw is None else raw).decode(), "GITHUB_OUTPUT": str(output),
           "RUNNER_TEMP": str(tmp_path), "SERVER": "0.22.416", "BUNDLE": "1", "PACKAGE": "1",
           "FAKE_RELEASE_SEQUENCE": json.dumps(sequence) if sequence is not None else "",
           "CREATED_THIS_RUN": "true" if extra.get("ACTION") == "create" else "",
           "CREATED_RELEASE_MANIFEST_SHA": extra.get("CREATED_MANIFEST_SHA", ""),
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


def test_same_run_new_draft_visibility_retry_reuses_read_only_until_exact_asset(tmp_path):
    publish = "Verify and publish complete immutable draft"
    draft = release(draft=True)
    expected = "sha256:" + hashlib.sha256(encoded()).hexdigest()
    result, _ = execute_step(tmp_path, publish, [[draft]], sequence=[[[]], [[draft]]],
                             ACTION="create", CREATED_MANIFEST_SHA=expected)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr.count("LIST_OBSERVATION") == 2
    assert result.stderr.count("VISIBILITY_SLEEP") == 1
    assert result.stderr.count("PATCH_RELEASE") == 1
    assert "CREATE_DRAFT" not in result.stderr and "PUSH_TAG" not in result.stderr


@pytest.mark.parametrize("action,expected_observations", [("create", 4), ("resume", 1)])
def test_missing_draft_retry_is_bounded_and_only_for_same_run_creation(tmp_path, action, expected_observations):
    publish = "Verify and publish complete immutable draft"
    expected = "sha256:" + hashlib.sha256(encoded()).hexdigest()
    result, _ = execute_step(tmp_path, publish, [[]], ACTION=action, CREATED_MANIFEST_SHA=expected)
    assert result.returncode != 0
    assert result.stderr.count("LIST_OBSERVATION") == expected_observations
    assert result.stderr.count("VISIBILITY_SLEEP") == expected_observations - 1
    assert "PATCH_RELEASE" not in result.stderr


@pytest.mark.parametrize("fault", ["partial", "published", "api", "changed_asset"])
def test_visibility_retry_never_retries_visible_inconsistency_or_api_failure(tmp_path, fault):
    publish = "Verify and publish complete immutable draft"
    draft = release(draft=True)
    expected = "sha256:" + hashlib.sha256(encoded()).hexdigest()
    extra = {}
    visible = draft
    if fault == "partial":
        visible = {**draft, "assets": []}
    elif fault == "published":
        visible = release()
    elif fault == "api":
        extra["FAKE_API_ERROR_AT"] = "2"
    else:
        visible = release(draft=True, raw=encoded({**manifest(), "source_commit": "b" * 40}))
        extra["raw"] = encoded({**manifest(), "source_commit": "b" * 40})
    result, _ = execute_step(tmp_path, publish, [[visible]], sequence=[[[]], [[visible]]],
                             ACTION="create", CREATED_MANIFEST_SHA=expected, **extra)
    assert result.returncode != 0, result.stdout + result.stderr
    assert result.stderr.count("LIST_OBSERVATION") == 2
    assert result.stderr.count("VISIBILITY_SLEEP") == 1
    assert "PATCH_RELEASE" not in result.stderr


@pytest.mark.parametrize("fault", ["missing_creation", "changed_generated", "wrong_tag", "mismatched_creation_hash"])
def test_only_exact_same_run_creation_evidence_can_observe_missing_draft(tmp_path, fault):
    publish = "Verify and publish complete immutable draft"
    expected = "sha256:" + hashlib.sha256(encoded()).hexdigest()
    extra = {}
    if fault == "missing_creation":
        extra["CREATED_THIS_RUN"] = ""
    elif fault == "changed_generated":
        extra["generated_raw"] = encoded({**manifest(), "source_commit": "b" * 40})
    elif fault == "wrong_tag":
        extra["tag_sha"] = "b" * 40
    else:
        extra["CREATED_RELEASE_MANIFEST_SHA"] = "sha256:" + "f" * 64
    result, _ = execute_step(tmp_path, publish, [[]], ACTION="create",
                             CREATED_MANIFEST_SHA=expected, **extra)
    assert result.returncode != 0
    assert "LIST_OBSERVATION" not in result.stderr
    assert "PATCH_RELEASE" not in result.stderr


def test_create_step_emits_evidence_only_after_exact_successful_draft_creation(tmp_path):
    create = "Create GitHub Release draft with immutable asset"
    expected = "sha256:" + hashlib.sha256(encoded()).hexdigest()
    result, outputs = execute_step(tmp_path, create, [[]], CREATED_MANIFEST_SHA=expected)
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs == {"created": "true", "manifest-sha": expected}
    assert "CREATE_DRAFT" in result.stderr and "PUSH_TAG" in result.stderr
    failed, outputs = execute_step(tmp_path, create, [[]], CREATED_MANIFEST_SHA=expected, FAKE_CREATE_ERROR="yes")
    assert failed.returncode != 0 and outputs == {}
    changed, outputs = execute_step(tmp_path, create, [[]], CREATED_MANIFEST_SHA="sha256:" + "f" * 64)
    assert changed.returncode != 0 and outputs == {}
    assert "PUSH_TAG" not in changed.stderr and "CREATE_DRAFT" not in changed.stderr
