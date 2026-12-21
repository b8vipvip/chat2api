"""Exercise the updater's actual hotfix branch without touching Docker or Git."""

import json
import os
from pathlib import Path
import subprocess
import textwrap

import pytest


ROOT = Path(__file__).resolve().parents[1]
PREFLIGHT = "Previous version was unhealthy before update"


def _run(tmp_path, *, hotfix, hotfix_exit=2, image_check='{"ci_status":"success","status":"success","failed_check":""}', image_exit=0):
    source = (ROOT / "scripts" / "chat2api_server_update.sh").read_text(encoding="utf-8")
    start = source.index(
        'if [[ "$SMART_UPDATE_MODE" == "runtime-hotfix" && -f "$SMART_APPLY_TOOL" ]]; then\n'
        '  SMART_HOTFIX_ATTEMPTED="true"'
    )
    end = source.index('\nwrite_status "running" "strategy"', start)
    setup = textwrap.dedent(r'''
        set -euo pipefail
        DATA_DIR="$APP_DIR"
        DEPLOYMENT_FILE="$DATA_DIR/deployment.json"
        SMART_APPLY_TOOL="$DATA_DIR/mock.py"
        FROM_COMMIT=old
        TARGET_COMMIT=exact-target
        SMART_UPDATE_MODE=runtime-hotfix
        log() { printf "LOG %s\n" "$*"; }
        write_status() { printf "STATUS %s\n" "$*"; }
        health_port() { echo 1080; }
        docker() { echo synthetic-container; }
        cleanup() { :; }
    ''')
    script = tmp_path / "test_handoff.sh"
    script.write_text(
        setup + source[start:end]
        + '\nprintf "IMAGE flags=%s|%s status=%s\\n" "$SMART_HOTFIX_ATTEMPTED" "$DEPLOYMENT_STARTED" "$CI_STATUS"\n',
        encoding="utf-8",
    )
    (tmp_path / "mock.py").write_text(textwrap.dedent('''
        import os
        import sys
        args = sys.argv[1:]
        if "--check-ci-only" in args:
            assert args == [
                "--check-ci-only", "--repo", "chat2api", "--target-sha", "exact-target",
                "--required-check", "CI", "--required-check", "Production image smoke",
            ]
            print(os.environ["IMAGE_CHECK"])
            sys.exit(int(os.environ["IMAGE_EXIT"]))
        print(os.environ["HOTFIX_PAYLOAD"])
        sys.exit(int(os.environ["HOTFIX_EXIT"]))
    '''), encoding="utf-8")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    receipt = "def write_json_atomic(path, value):\n    path.write_text(__import__('json').dumps(value))\n"
    (scripts / "chat2api_update_storage.py").write_text(receipt, encoding="utf-8")
    return subprocess.run(
        ["bash", script], capture_output=True, text=True, timeout=10,
        env={**os.environ, "APP_DIR": str(tmp_path), "HOTFIX_PAYLOAD": json.dumps(hotfix),
             "HOTFIX_EXIT": str(hotfix_exit), "IMAGE_CHECK": image_check, "IMAGE_EXIT": str(image_exit)},
    )


def _preflight(**fields):
    return {"error": PREFLIGHT, "ci_status": "", "failed_check": "", "status": "failed",
            "mutated": False, "failure_kind": "unhealthy_baseline",
            "rollback_result": "not_required", "rollback_succeeded": False, **fields}


@pytest.mark.parametrize("fields", [{}, {"ci_status": None, "failed_check": None}])
def test_verified_image_handoff_preserves_empty_fields_and_never_records_hotfix_success(tmp_path, fields):
    run = _run(tmp_path, hotfix=_preflight(**fields))
    assert run.returncode == 0, run.stdout + run.stderr
    assert "IMAGE flags=false|false status=success" in run.stdout
    assert "STATUS succeeded" not in run.stdout
    assert not (tmp_path / "deployment.json").exists()


@pytest.mark.parametrize("error", [
    _preflight(ci_status="success", failed_check="old check"),
    _preflight(mutated=True),
    _preflight(failure_kind="unknown"),
    _preflight(rollback_succeeded=None),
    {"error": "unrelated failure", "rollback_result": "not_required"},
    {"error": PREFLIGHT, "rollback_result": "failed"},
    {"error": PREFLIGHT, "rollback_result": "succeeded", "rollback_succeeded": True},
    {"error": PREFLIGHT, "rollback_result": "not_required", "rollback_succeeded": True},
    {"error": PREFLIGHT},
])
def test_handoff_is_denied_if_pre_mutation_rejection_is_not_confirmed(tmp_path, error):
    run = _run(tmp_path, hotfix=error)
    assert run.returncode == 2, run.stdout + run.stderr
    assert "guarded runtime update failed" in run.stdout
    assert "IMAGE" not in run.stdout
    assert "STATUS succeeded" not in run.stdout
    assert not (tmp_path / "deployment.json").exists()


@pytest.mark.parametrize(("check", "rc"), [
    ('{"ci_status":"pending"}', 0), ('invalid JSON', 0), ('{"ci_status":"success"}', 8),
])
def test_handoff_requires_both_exact_sha_checks(tmp_path, check, rc):
    run = _run(tmp_path, hotfix=_preflight(), image_check=check, image_exit=rc)
    assert run.returncode == 8, run.stdout + run.stderr
    assert "Production image fallback blocked" in run.stdout
    assert "IMAGE" not in run.stdout
    assert "STATUS succeeded" not in run.stdout
    assert not (tmp_path / "deployment.json").exists()


def test_actual_successful_hotfix_still_records_its_receipt(tmp_path):
    run = _run(tmp_path, hotfix={
        "changed_files": [], "schema": "gptauto.runtime-hotfix/v1", "repo": "chat2api",
        "deployed_sha": "exact-target", "previous_sha": "old", "container_id": "synthetic-container",
    }, hotfix_exit=0)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "STATUS succeeded" in run.stdout
    assert "IMAGE" not in run.stdout
    receipt = json.loads((tmp_path / "deployment.json").read_text(encoding="utf-8"))
    assert receipt["commit"] == "exact-target"
    assert receipt["update_mode"] == "runtime-hotfix"
