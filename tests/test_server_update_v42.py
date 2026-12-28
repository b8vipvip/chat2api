from __future__ import annotations

import json
import os
import shlex
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.server_update_patch as update_patch
from app.server_update_patch import install_server_update_patch
from app.telemetry import current_deployment_start


ROOT = Path(__file__).resolve().parents[1]


class Settings:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir


class Sessions:
    def authenticate(self, token: str | None) -> bool:
        return token == "admin-ok"


def app_for(path: Path) -> FastAPI:
    app = FastAPI()
    app.state.settings = Settings(path)
    app.state.admin_sessions = Sessions()
    install_server_update_patch(app)
    return app


def test_update_api_is_session_protected_and_only_queues_fixed_request(tmp_path, monkeypatch):
    async def fake_remote(_app, *, refresh=False):
        return {
            "ok": True,
            "sha": "b" * 40,
            "short_sha": "b" * 12,
            "message": "remote main",
            "url": "https://github.com/b8vipvip/chat2api/commit/" + "b" * 40,
        }

    monkeypatch.setattr(update_patch, "_remote_main", fake_remote)
    (tmp_path / update_patch.UPDATER_MARKER_NAME).write_text(
        json.dumps({"installed": True, "mode": "systemd-path", "app_dir": "/opt/chat2api"}),
        encoding="utf-8",
    )
    (tmp_path / update_patch.DEPLOYMENT_NAME).write_text(
        json.dumps({"commit": "a" * 40, "branch": "main"}), encoding="utf-8"
    )
    app = app_for(tmp_path)

    with TestClient(app) as client:
        denied = client.get("/api/admin/server-update/status")
        assert denied.status_code == 401

        client.cookies.set("chat2api_admin_session", "admin-ok")
        overview = client.get("/api/admin/server-update?refresh=1")
        assert overview.status_code == 200
        payload = overview.json()
        assert payload["repository"] == "b8vipvip/chat2api"
        assert payload["branch"] == "main"
        assert payload["update_available"] is True
        assert payload["updater"]["installed"] is True
        assert payload["updater"]["install_command"].endswith("install_chat2api_server_updater.sh")

        queued = client.post(
            "/api/admin/server-update/start",
            json={"confirm": True, "use_build_cache": False},
        )
        assert queued.status_code == 202
        assert queued.json()["use_build_cache"] is False
        request = json.loads((tmp_path / update_patch.UPDATE_REQUEST_NAME).read_text(encoding="utf-8"))
        assert request["repository"] == "b8vipvip/chat2api"
        assert request["branch"] == "main"
        assert request["request_id"].startswith("upd_")
        assert request["use_build_cache"] is False
        assert stat.S_IMODE((tmp_path / update_patch.UPDATE_STATUS_NAME).stat().st_mode) == 0o600
        assert stat.S_IMODE((tmp_path / update_patch.UPDATE_REQUEST_NAME).stat().st_mode) == 0o600
        assert "command" not in request
        assert "shell" not in request

        status = client.get("/api/admin/server-update/status").json()
        assert status["status"] == "queued"
        assert status["updater_installed"] is True

        duplicate = client.post("/api/admin/server-update/start", json={"confirm": True})
        assert duplicate.status_code == 409


def _pkt(payload: bytes) -> bytes:
    return f"{len(payload) + 4:04x}".encode("ascii") + payload


def test_git_smart_http_parser_extracts_main_without_rest_api_quota():
    head = b"a" * 40
    main = b"b" * 40
    advertised = (
        _pkt(b"# service=git-upload-pack\n")
        + b"0000"
        + _pkt(head + b" HEAD\x00multi_ack thin-pack side-band\n")
        + _pkt(main + b" refs/heads/main\n")
        + b"0000"
    )
    assert update_patch._git_smart_main_sha(advertised) == "b" * 40


def test_update_console_and_host_scripts_use_narrow_systemd_boundary():
    ui = (ROOT / "app" / "admin_server_update.js").read_text(encoding="utf-8")
    patch = (ROOT / "app" / "server_update_patch.py").read_text(encoding="utf-8")
    installer = (ROOT / "scripts" / "install_chat2api_server_updater.sh").read_text(encoding="utf-8")
    updater = (ROOT / "scripts" / "chat2api_server_update.sh").read_text(encoding="utf-8")
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    entry = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    updater_commands = " ".join(updater.replace(chr(92) + "\n", " ").split())

    for token in (
        "版本更新",
        "检查并智能更新",
        "systemd.path + 固定更新脚本",
        "install_chat2api_server_updater.sh",
        "/api/admin/server-update/start",
        "使用 Docker 构建缓存（推荐）",
        "use_build_cache",
        "terminalTransition",
        "previousState !== data.status",
        "updCiStatus",
        "updFailedCheck",
        "updErrorDetail",
        "updRollbackResult",
        "updPin",
        "定版列表",
        "/api/admin/server-update/pin",
        "/api/admin/server-update/restore",
        "rollback_result",
        "failed_check",
        "error_detail",
        "ci_status",
    ):
        assert token in ui
    assert "confirm(" not in ui
    # Only the existing fixed, Boolean, per-request Engine option is added.
    assert 'const useEngineProgress = useBuildCache && Boolean($("updUseEngineProgress")?.checked);' in ui
    assert (
        'callApi("/api/admin/server-update/start", {method: "POST", body: {'
        ' confirm: true, use_build_cache: useBuildCache, use_engine_progress: useEngineProgress, }});'
        in " ".join(ui.split())
    )
    assert "server-pinned-releases" in patch
    assert 'GITHUB_REPOSITORY = "b8vipvip/chat2api"' in patch
    assert "GITHUB_SMART_REFS" in patch
    assert '"source": "git-smart-http"' in patch
    assert 'os.getenv("CHAT2API_GITHUB_TOKEN")' in patch
    assert 'UPDATE_REQUEST_NAME = "admin-update-request.json"' in patch
    assert 'PathExists=${DATA_DIR}/admin-update-request.json' in installer
    assert "chat2api-admin-update.service" in installer
    assert 'chmod 0644 "$UPDATER_SCRIPT"' in installer
    assert 'chmod 755 "$UPDATER_SCRIPT"' not in installer
    assert 'ensure-dir "$DATA_DIR"' in installer
    assert "write_json_atomic" in installer
    assert "git -C \"$APP_DIR\" config http.version HTTP/1.1" in updater
    assert "fetch_main" in updater
    assert "normalize_legacy_updater_mode" in updater
    assert "read_use_build_cache" in updater
    assert 'LOCK_FILE="${DATA_DIR}/.admin-update.lock"' in updater
    assert 'exec 9<>"$LOCK_FILE"' in updater
    assert "chat2api_update_storage.py" in updater
    assert 'ensure-dir "$DATA_DIR"' in updater
    assert 'truncate-log "$LOG_FILE"' in updater
    assert 'tee-log "$LOG_FILE"' in updater
    assert updater.index('exec 9<>"$LOCK_FILE"') < updater.index('truncate-log "$LOG_FILE"')
    assert 'read-request-field "$REQUEST_FILE" "$1"' in updater
    assert 'REQUEST_ACTION="$(read_request_field action)"' in updater
    assert 'REQUEST_ACTION" == "restore"' in updater
    assert 'chat2api_server_pins.py' in updater
    assert 'git -C "$APP_DIR" ls-files --others --exclude-standard -- app chrome_extension scripts Dockerfile requirements.txt .dockerignore' in updater
    assert 'CI_STATUS="not_required"' in updater
    assert 'ROLLBACK_SOURCE_COMMIT' in updater
    assert 'read-request-id "$REQUEST_FILE"' in updater
    assert 'read-build-cache "$REQUEST_FILE"' in updater
    assert 'copy-file "$APP_DIR/docker-compose.yml" "$LOCAL_COMPOSE_BACKUP_FILE" --mode 0600' in updater_commands
    assert 'copy-file "$LOCAL_COMPOSE_MERGED_FILE" "$APP_DIR/docker-compose.yml" --mode 0644' in updater_commands
    assert 'mktemp /tmp/chat2api-update-version.XXXXXX' in updater
    assert 'mktemp -d /tmp/chat2api-env.XXXXXX' in updater
    assert 'mktemp /run/chat2api-github-known-hosts.XXXXXX' in updater
    assert 'LOCAL_COMPOSE_BACKUP_CREATED="true"' in updater
    assert 'LOCAL_COMPOSE_BACKUP_RESTORED="true"' in updater
    assert 'ENV_BACKUP_RESTORED="false"' in updater
    assert 'LOCAL_COMPOSE_BACKUP_RESTORED="false"' in updater
    assert 'preserving docker-compose backup because restoration was not confirmed' in updater
    assert 'preserved docker-compose backup is missing; refusing to claim restoration' in updater
    assert 'preserved .env backup is missing; refusing to claim restoration' in updater
    assert 'UPDATE_SUCCEEDED="true"' in updater
    assert 'copy-file "$APP_DIR/.env" "$ENV_BACKUP" --mode 0600' in updater_commands
    assert 'copy-file "$ENV_BACKUP" "$APP_DIR/.env" --mode 0600' in updater_commands
    assert 'cp -a "$APP_DIR/.env" "$ENV_BACKUP"' not in updater
    assert 'cp -a "$ENV_BACKUP" "$APP_DIR/.env"' not in updater
    assert 'git_rc == 0 && env_rc == 0 && compose_rc == 0' in updater
    assert updater.index('CODE_SWITCHED="true"') < updater.index('git -C "$APP_DIR" checkout "$BRANCH"')
    # Consume only the validated request. EXIT cannot unlink a later enqueue.
    guard = updater.index('if [[ -n "${CHAT2API_BOOTSTRAP_REQUEST:-}"')
    assert guard < updater.index('rm -f -- "$REQUEST_FILE"', guard) < updater.index('case "$REQUEST_ACTION" in', guard)
    assert 'rm -f -- "$REQUEST_FILE"' not in updater.split("cleanup() {", 1)[1].split("on_exit() {", 1)[0]
    assert 'trap - EXIT' in updater
    assert ': > "$LOG_FILE"' not in updater
    assert 'tee -a "$LOG_FILE"' not in updater
    assert "path.read_text(" not in updater
    assert "temp.write_text(" not in updater
    assert "DOCKER_BUILDKIT=1 docker compose build" in updater
    assert 'args+=(--no-cache)' in updater
    assert 'DOCKER_BUILDKIT=1 docker compose build "${args[@]}"' in updater
    assert "wait_health" in updater
    assert 'reader = getattr(sys.stdin.buffer, "read1", sys.stdin.buffer.read)' in (
        ROOT / "scripts" / "chat2api_update_storage.py"
    ).read_text(encoding="utf-8")
    assert "--check-ci-only" in updater
    assert "DEPLOYMENT_STARTED" in updater
    assert "failed_check" in updater
    assert "rollback_result" in updater
    assert "/var/run/docker.sock" not in compose
    assert "install_server_update_patch(app)" in entry
    assert entry.rfind("install_server_update_patch(app)") > entry.rfind("install_linux_worker_diagnostics_patch(app)")


def test_update_scripts_and_ui_parse():
    for filename in (
        "scripts/install_chat2api_server_updater.sh",
        "scripts/chat2api_server_update.sh",
    ):
        result = subprocess.run(
            ["bash", "-n", str(ROOT / filename)], capture_output=True, text=True, check=False
        )
        assert result.returncode == 0, result.stderr

    py = subprocess.run(
        [
            sys.executable, "-m", "py_compile",
            str(ROOT / "scripts" / "chat2api_update_storage.py"),
            str(ROOT / "scripts" / "chat2api_server_pins.py"),
            str(ROOT / "scripts" / "chat2api_update_reconcile.py"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert py.returncode == 0, py.stderr

    js = subprocess.run(
        ["node", "--check", str(ROOT / "app" / "admin_server_update.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert js.returncode == 0, js.stderr

def test_update_preserves_only_docker_compose_local_override_and_recovers_it_after_forced_exit():
    updater = (ROOT / "scripts" / "chat2api_server_update.sh").read_text(encoding="utf-8")
    reconcile = (ROOT / "scripts" / "chat2api_update_reconcile.py").read_text(encoding="utf-8")
    assert "LOCAL_COMPOSE_BACKUP_FILE=" in updater
    assert ".admin-update-docker-compose.backup" in updater
    assert "prepare_local_compose_override" in updater
    assert 'git -C "$APP_DIR" merge-file -p -q' in updater
    assert "reapplied merged local docker-compose.yml" in updater
    assert 'if [[ "$path" != "docker-compose.yml" ]]' in updater
    assert "read_bytes, read_json, validate_directory, write_bytes_atomic" in reconcile
    assert "write_bytes_atomic(compose_target, backup_bytes, mode=0o644)" in reconcile


def test_update_state_and_log_helpers_reject_symlinked_files(tmp_path):
    status_target = tmp_path / "outside-update-status"
    status_target.write_text('{"status":"running"}', encoding="utf-8")
    status = tmp_path / update_patch.UPDATE_STATUS_NAME
    status.symlink_to(status_target)
    assert update_patch._read_json(status) == {}
    with pytest.raises(RuntimeError, match="symbolic link"):
        update_patch._write_json_atomic(status, {"status": "queued"})
    assert status_target.read_text(encoding="utf-8") == '{"status":"running"}'

    log_target = tmp_path / "outside-update-log"
    log_target.write_text("sensitive external log line\\n", encoding="utf-8")
    log = tmp_path / update_patch.UPDATE_LOG_NAME
    log.symlink_to(log_target)
    assert update_patch._tail_log(log) == []
    assert log_target.read_text(encoding="utf-8") == "sensitive external log line\\n"


def test_status_payload_exposes_ci_failure_and_rollback_evidence(tmp_path):
    (tmp_path / update_patch.UPDATE_STATUS_NAME).write_text(json.dumps({
        "status": "failed",
        "stage": "verify",
        "percent": 44,
        "message": "GitHub Actions 精确提交校验未通过",
        "ci_status": "failure",
        "failed_check": "CI=cancelled",
        "error_detail": "Required exact-SHA GitHub Actions failed or were cancelled: CI=cancelled",
        "rollback_result": "not_required",
        "rollback_succeeded": False,
    }), encoding="utf-8")
    payload = update_patch._status_payload(app_for(tmp_path))
    assert payload["ci_status"] == "failure"
    assert payload["failed_check"] == "CI=cancelled"
    assert "cancelled" in payload["error_detail"]
    assert payload["rollback_result"] == "not_required"
    assert payload["rollback_succeeded"] is False


def test_concurrent_api_workers_cannot_queue_two_server_updates(tmp_path, monkeypatch):
    (tmp_path / update_patch.UPDATER_MARKER_NAME).write_text(
        json.dumps({"installed": True, "mode": "systemd-path"}),
        encoding="utf-8",
    )
    app = app_for(tmp_path)
    original_status = update_patch._status_payload
    counter_lock = threading.Lock()
    active = 0
    peak_active = 0

    def slow_status(app_state):
        nonlocal active, peak_active
        with counter_lock:
            active += 1
            peak_active = max(peak_active, active)
        try:
            time.sleep(0.08)
            return original_status(app_state)
        finally:
            with counter_lock:
                active -= 1

    monkeypatch.setattr(update_patch, "_status_payload", slow_status)

    def start_update():
        with TestClient(app) as client:
            client.cookies.set("chat2api_admin_session", "admin-ok")
            return client.post(
                "/api/admin/server-update/start",
                json={"confirm": True},
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: start_update(), range(2)))

    assert sorted(statuses) == [202, 409]
    assert peak_active == 1, "the status check and queue write must share one cross-worker lock"
    request = json.loads((tmp_path / update_patch.UPDATE_REQUEST_NAME).read_text(encoding="utf-8"))
    assert request["request_id"].startswith("upd_")
    assert stat.S_IMODE((tmp_path / update_patch.UPDATE_STATUS_NAME).stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / update_patch.UPDATE_REQUEST_NAME).stat().st_mode) == 0o600


def test_telemetry_deployment_filter_does_not_follow_update_status_symlink(tmp_path):
    target = tmp_path / "outside-deployment-status"
    target.write_text(json.dumps({
        "status": "succeeded",
        "deployed_commit": "b" * 40,
        "completed_at": "2026-11-22T00:00:00+00:00",
    }), encoding="utf-8")
    (tmp_path / update_patch.UPDATE_STATUS_NAME).symlink_to(target)
    assert current_deployment_start(tmp_path, "b" * 40) is None
    assert json.loads(target.read_text(encoding="utf-8"))["status"] == "succeeded"



def test_host_updater_retries_only_the_known_ubuntu_docker_hub_404():
    updater = (ROOT / "scripts" / "chat2api_server_update.sh").read_text(encoding="utf-8")
    assert "run_compose_build" in updater
    assert "failed to resolve source metadata for docker.io/library/ubuntu:24\\.04" in updater
    assert "docker.io/library/ubuntu:24\\.04: not found" in updater
    assert "public.ecr.aws/docker/library/ubuntu:24.04" in updater
    assert 'run_compose_build "" "public.ecr.aws/docker/library/ubuntu:24.04"' in updater
    assert "full Compose build" in updater
    smoke = (ROOT / ".github" / "workflows" / "production-image-smoke.yml").read_text(encoding="utf-8")
    assert "--build-arg VIDEO_RENDERER_BASE_IMAGE=mirror.gcr.io/library/ubuntu:24.04" in smoke
    assert "docker compose config -q" in updater
    bootstrap = (ROOT / "scripts" / "chat2api_server_update_bootstrap.sh").read_text(encoding="utf-8")
    assert 'grep -Fq "public.ecr.aws/docker/library/ubuntu:24.04" "$TEMP_SCRIPT"' in bootstrap
    assert "mirror.gcr.io/library/ubuntu:24.04" not in bootstrap



@pytest.mark.parametrize(
    ("failure_message", "expect_fallback"),
    [
        (
            "failed to resolve source metadata for docker.io/library/ubuntu:24.04: not found",
            True,
        ),
        (
            "failed to resolve source metadata for docker.io/library/node:22: not found",
            False,
        ),
    ],
)
def test_host_updater_build_fallback_is_narrow_and_preserves_no_cache(
    tmp_path, failure_message, expect_fallback
):
    updater = (ROOT / "scripts" / "chat2api_server_update.sh").read_text(encoding="utf-8")
    start = updater.index("run_compose_build() {")
    end = updater.index("\nservice_container_ids() {", start)
    functions = updater[start:end]

    # The updater now binds image provenance to its exact helper from Git.
    # Use a disposable real commit, not a fabricated target ref.
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    helper = scripts / "chat2api_image_receipt.py"
    helper.write_bytes((ROOT / "scripts" / helper.name).read_bytes())
    # The local-image build now requires the target checkout's real version contract.
    runtime = tmp_path / "app" / "runtime_contract.py"
    runtime.parent.mkdir()
    runtime.write_text('SERVER_RUNTIME_VERSION = "0.22.901"\n', encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "scripts/chat2api_image_receipt.py", "app/runtime_contract.py"], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "-qm", "image receipt helper"], cwd=tmp_path, check=True)
    target = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True).strip()

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(
        """#!/usr/bin/env bash
set -Eeuo pipefail
printf '%s\\n' "$*" >> "$DOCKER_CALLS"
if [[ "$*" == "compose config -q" ]]; then
  exit 0
fi
if [[ "$*" == "compose config --format json" ]]; then
  echo '{"name":"test-project","services":{"chat2api":{"image":"chat2api:local"}}}'
  exit 0
fi
if [[ "$*" == "image inspect --format {{.Id}} chat2api:local" ]]; then
  echo sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
  exit 0
fi
if [[ "$*" == *"compose build"* && "$*" != *"VIDEO_RENDERER_BASE_IMAGE="* ]]; then
  printf '%s\\n' "$FAIL_MESSAGE" >&2
  exit 17
fi
exit 0
""",
        encoding="utf-8",
    )
    docker.chmod(0o755)

    calls = tmp_path / "docker-calls.log"
    env = os.environ.copy()
    env.update(
        {
            "PATH": str(bin_dir) + os.pathsep + env.get("PATH", ""),
            "DOCKER_CALLS": str(calls),
            "FAIL_MESSAGE": failure_message,
        }
    )
    shell = "\n".join(
        [
            "set -Eeuo pipefail",
            "APP_DIR=" + shlex.quote(str(tmp_path)),
            "USE_BUILD_CACHE=false",
            "TARGET_COMMIT=" + shlex.quote(target),
            'log() { printf "%s\\n" "$*" >&2; }',
            functions,
            "build_new_image",
            'printf "prepared_source=%s\\n" "$PREPARED_IMAGE_SOURCE"',
        ]
    )
    result = subprocess.run(
        ["bash", "-c", shell],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=20,
    )
    recorded = calls.read_text(encoding="utf-8").splitlines()
    assert recorded[0] == "compose config -q"
    assert "--no-cache" in recorded[1]
    assert "CHAT2API_RELEASE_VERSION=0.22.901" in recorded[1]
    if expect_fallback:
        assert result.returncode == 0, result.stderr
        assert len(recorded) == 5
        assert recorded[3:] == ["compose config --format json", "image inspect --format {{.Id}} chat2api:local"]
        assert "prepared_source=local-build-renderer-mirror-no-cache" in result.stdout
        assert "--no-cache" in recorded[2]
        assert "CHAT2API_RELEASE_VERSION=0.22.901" in recorded[2]
        assert "VIDEO_RENDERER_BASE_IMAGE=public.ecr.aws/docker/library/ubuntu:24.04" in recorded[2]
    else:
        assert result.returncode == 17
        assert len(recorded) == 2
        assert "public.ecr.aws" not in "\n".join(recorded)


def test_runtime_hotfix_preflight_health_failure_falls_back_only_before_mutation():
    updater = (ROOT / "scripts" / "chat2api_server_update.sh").read_text(encoding="utf-8")
    hotfix = (ROOT / ".github" / "gptauto" / "runtime_hotfix.py").read_text(encoding="utf-8")

    assert "wait_health(health_url, tries=5)" in hotfix
    assert 'UPDATE_ERROR_DETAIL" == "Previous version was unhealthy before update"' in updater
    assert 'ROLLBACK_RESULT" == "not_required"' in updater
    assert 'SMART_UPDATE_MODE="verified-image"' in updater
    assert '--required-check "Production image smoke"' in updater
    assert "switching to verified Docker image deployment" in updater
    # Unknown failures or rollback paths must not silently fall through to build.
    assert 'else\n      CURRENT_STAGE="hotfix"' in updater
    assert 'exit "$hotfix_rc"' in updater


def test_terminal_bootstrap_blocks_console_before_status_is_written(tmp_path):
    (tmp_path / update_patch.UPDATER_MARKER_NAME).write_text('{"installed":true}')
    app = app_for(tmp_path)
    with TestClient(app) as client, update_patch.private_file_lock(tmp_path / ".admin-update-bootstrap.lock"):
        client.cookies.set("chat2api_admin_session", "admin-ok")
        response = client.post("/api/admin/server-update/start", json={"confirm": True})
        assert response.status_code == 409
        assert not (tmp_path / update_patch.UPDATE_REQUEST_NAME).exists()
        assert not (tmp_path / update_patch.UPDATE_STATUS_NAME).exists()


def test_status_payload_distinguishes_prepared_and_deployed_image_sources(tmp_path):
    status_path = tmp_path / update_patch.UPDATE_STATUS_NAME
    status_path.write_text(json.dumps({
        "status": "succeeded",
        "prepared_image_source": "local-build-cache",
        "deployed_image_source": "local-build-cache",
    }), encoding="utf-8")
    payload = update_patch._status_payload(app_for(tmp_path))
    assert payload["prepared_image_source"] == payload["deployed_image_source"] == "local-build-cache"
    status_path.write_text(json.dumps({
        "status": "failed",
        "prepared_image_source": "ghcr-verified",
        "deployed_image_source": "ghcr-verified",
    }), encoding="utf-8")
    payload = update_patch._status_payload(app_for(tmp_path))
    assert payload["prepared_image_source"] == "ghcr-verified"
    assert payload["deployed_image_source"] == ""
    status_path.write_text(json.dumps({
        "status": "succeeded",
        "prepared_image_source": {"unexpected": "value"},
        "deployed_image_source": "arbitrary-untrusted-value",
    }), encoding="utf-8")
    payload = update_patch._status_payload(app_for(tmp_path))
    assert payload["prepared_image_source"] == payload["deployed_image_source"] == ""


@pytest.mark.parametrize("body, expected", [
    ({}, False),
    ({"use_engine_progress": False}, False),
    ({"use_engine_progress": True}, True),
])
def test_server_update_engine_progress_is_per_request_and_defaults_false(tmp_path, body, expected):
    app = app_for(tmp_path)
    (tmp_path / update_patch.UPDATER_MARKER_NAME).write_text(
        json.dumps({"installed": True, "mode": "systemd-path"}), encoding="utf-8")
    with TestClient(app) as client:
        denied = client.post("/api/admin/server-update/start", json=body)
        assert denied.status_code == 401
        assert not (tmp_path / update_patch.UPDATE_REQUEST_NAME).exists()
        client.cookies.set("chat2api_admin_session", "admin-ok")
        result = client.post("/api/admin/server-update/start", json=body)
        assert result.status_code == 202, result.text
        assert result.json()["use_engine_progress"] is expected
        request = update_patch._read_json(tmp_path / update_patch.UPDATE_REQUEST_NAME)
        assert request["use_engine_progress"] is expected
        assert request["action"] == "update" and request["repository"] == "b8vipvip/chat2api"
        status = client.get("/api/admin/server-update/status").json()
        assert status["use_engine_progress"] is expected


@pytest.mark.parametrize("body", [
    {"use_engine_progress": None}, {"use_engine_progress": "true"},
    {"use_engine_progress": 1}, {"use_engine_progress": {}},
    {"use_engine_progress": True, "use_build_cache": False},
])
def test_engine_progress_invalid_flag_never_queues_request(tmp_path, body):
    app = app_for(tmp_path)
    (tmp_path / update_patch.UPDATER_MARKER_NAME).write_text('{"installed":true}', encoding="utf-8")
    with TestClient(app) as client:
        client.cookies.set("chat2api_admin_session", "admin-ok")
        result = client.post("/api/admin/server-update/start", json=body)
        assert result.status_code == 400
        assert not (tmp_path / update_patch.UPDATE_REQUEST_NAME).exists()
        assert not (tmp_path / update_patch.UPDATE_STATUS_NAME).exists()


def test_restore_rejects_engine_progress_flag_before_enqueue(tmp_path):
    app = app_for(tmp_path)
    with TestClient(app) as client:
        client.cookies.set("chat2api_admin_session", "admin-ok")
        result = client.post("/api/admin/server-update/restore", json={
            "confirm": True, "pin_id": "pin_" + "a" * 18, "use_engine_progress": True,
        })
        assert result.status_code == 400
        assert not (tmp_path / update_patch.UPDATE_REQUEST_NAME).exists()



def test_overview_samples_local_deployment_after_remote_await(tmp_path, monkeypatch):
    old_sha, new_sha = "a" * 40, "b" * 40
    deployment = tmp_path / update_patch.DEPLOYMENT_NAME
    status = tmp_path / update_patch.UPDATE_STATUS_NAME
    update_patch._write_json_atomic(deployment, {"commit": old_sha})
    update_patch._write_json_atomic(status, {"status": "running", "target_commit": new_sha})

    async def fake_remote(_app, *, refresh=False):
        # Match host publication ordering: record first, then terminal status.
        update_patch._write_json_atomic(deployment, {"commit": new_sha})
        update_patch._write_json_atomic(status, {"status": "succeeded", "target_commit": new_sha, "deployed_commit": new_sha})
        return {"ok": True, "sha": new_sha}

    monkeypatch.setattr(update_patch, "_remote_main", fake_remote)
    monkeypatch.setattr(update_patch, "active_runtime_code_sha", lambda: new_sha)
    with TestClient(app_for(tmp_path)) as client:
        client.cookies.set("chat2api_admin_session", "admin-ok")
        result = client.get("/api/admin/server-update?refresh=1")
    assert result.status_code == 200
    payload = result.json()
    assert payload["status"]["status"] == "succeeded"
    assert payload["deployment"]["commit"] == payload["deployed_commit"] == new_sha
    assert payload["runtime_code_sha"] == new_sha
    assert payload["runtime_drift"] is False and payload["update_available"] is False


def test_overview_terminal_status_snapshot_does_not_pair_with_old_deployment(tmp_path, monkeypatch):
    old_sha, new_sha = "a" * 40, "b" * 40
    deployment = tmp_path / update_patch.DEPLOYMENT_NAME
    update_patch._write_json_atomic(deployment, {"commit": old_sha})

    async def fake_remote(_app, *, refresh=False):
        return {"ok": True, "sha": new_sha}

    def fake_status(_app):
        update_patch._write_json_atomic(deployment, {"commit": new_sha})
        return {"status": "succeeded", "target_commit": new_sha, "deployed_commit": new_sha}

    monkeypatch.setattr(update_patch, "_remote_main", fake_remote)
    monkeypatch.setattr(update_patch, "_status_payload", fake_status)
    monkeypatch.setattr(update_patch, "active_runtime_code_sha", lambda: new_sha)
    with TestClient(app_for(tmp_path)) as client:
        client.cookies.set("chat2api_admin_session", "admin-ok")
        payload = client.get("/api/admin/server-update?refresh=1").json()
    assert payload["status"]["status"] == "succeeded"
    assert payload["deployed_commit"] == new_sha and not payload["runtime_drift"]


def test_overview_keeps_actual_persistent_runtime_drift_visible(tmp_path, monkeypatch):
    old_sha, new_sha = "a" * 40, "b" * 40
    update_patch._write_json_atomic(tmp_path / update_patch.DEPLOYMENT_NAME, {"commit": old_sha})
    update_patch._write_json_atomic(tmp_path / update_patch.UPDATE_STATUS_NAME, {"status": "succeeded", "target_commit": new_sha})
    async def fake_remote(_app, *, refresh=False):
        return {"ok": True, "sha": new_sha}
    monkeypatch.setattr(update_patch, "_remote_main", fake_remote)
    monkeypatch.setattr(update_patch, "active_runtime_code_sha", lambda: new_sha)
    with TestClient(app_for(tmp_path)) as client:
        client.cookies.set("chat2api_admin_session", "admin-ok")
        payload = client.get("/api/admin/server-update?refresh=1").json()
    assert payload["deployed_commit"] == old_sha
    assert payload["runtime_code_sha"] == new_sha
    assert payload["runtime_drift"] is True and payload["update_available"] is True
