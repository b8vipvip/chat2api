"""Run both host entry points in disposable Git worktrees. No Docker/network."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]

CHECKS = '''
import json, os, sys
scenario = os.environ["SCENARIO"]
def finish(rc, **payload):
    print(json.dumps(payload))
    raise SystemExit(rc)
assert sys.argv[sys.argv.index("--target-sha")+1] == os.environ["TARGET"]
assert os.environ["CHAT2API_BOOTSTRAP_COMMIT"] == os.environ["TARGET"]
if "--baseline-only" in sys.argv:
    finish(0, mode="runtime-hotfix")
if "--check-ci-only" in sys.argv:
    assert "CI" in sys.argv
    image = "Production image smoke" in sys.argv
    with open(os.environ["TRACE"],"a") as trace:
        print("image-check" if image else "ci-check", file=trace)
    if image and scenario == "smoke-failed":
        finish(3, status="failure", ci_status="failure")
    finish(3 if scenario == "bad-exit" else 0, status="success", ci_status="success",
           error="", detail="", failed_check="", rollback_result="not_required", rollback_succeeded=False)
if scenario == "no-evidence":
    finish(0, status="success")
finish(2, status="failed", error="Previous version was unhealthy before update",
       failure_kind="unhealthy_baseline", mutated=scenario == "mutated", ci_status="",
       failed_check="", rollback_result="not_required", rollback_succeeded=False)
'''


@pytest.mark.parametrize("manual,scenario,expected", [
    (True, "ok", 0), (False, "ok", 0), (True, "smoke-failed", 8),
    (False, "bad-exit", 8), (False, "no-evidence", 9), (True, "low-disk", 9), (True, "mutated", 2), (False, "wrong-sha", 6),
])
def test_verified_image_handoff(tmp_path, manual, scenario, expected):
    work = tmp_path / "app-dir"
    scripts = work / "scripts"
    data = work / "data"
    tools = work / ".github" / "gptauto"
    binary = tmp_path / "bin"
    for directory in (scripts, data, tools, binary, work / "app"):
        directory.mkdir(parents=True)
    for name in ("chat2api_server_update_bootstrap.sh", "chat2api_server_update.sh"):
        source = (ROOT / "scripts" / name).read_text()
        # Isolate the OS privilege check and /run, never request root in tests.
        source = source.replace("${EUID}", "0").replace("$EUID", "0")
        if scenario == "low-disk":
            source = source.replace("shutil.disk_usage(path).free", "0")
        (scripts / name).write_text(source.replace("/run/chat2api-", str(tmp_path) + "/chat2api-"))
    shutil.copy(ROOT / "scripts" / "chat2api_previous_image.py", scripts)
    shutil.copy(ROOT / "scripts" / "chat2api_image_receipt.py", scripts)
    shutil.copy(ROOT / "scripts" / "chat2api_update_storage.py", scripts)
    shutil.copy(ROOT / "scripts" / "chat2api_server_pins.py", scripts)
    (tools / "runtime_hotfix.py").write_text(CHECKS)
    (tools / "smart_update.py").write_text(
        """print('{"mode":"runtime-hotfix","required_checks":["CI"]}')"""
    )
    (work / "app" / "runtime_contract.py").write_text('SERVER_RUNTIME_VERSION = "0.22.901"\n')
    compose = work / "docker-compose.yml"
    compose_source = "services:\n  chat2api:\n    image: chat2api:old\n"
    compose.write_text(compose_source)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=work, text=True).strip()

    git("init", "-q", "-b", "main")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Test")
    git("remote", "add", "origin", "https://github.com/b8vipvip/chat2api.git")
    git("add", ".")
    git("commit", "-qm", "baseline")
    old = git("rev-parse", "HEAD")
    (work / "app" / "feature.py").write_text("enabled = True\n")
    git("add", ".")
    git("commit", "-qm", "target")
    target = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/main", target)
    git("reset", "--hard", old)
    compose.write_text(compose_source + "# local override\n")
    (work / ".env").write_text("CHAT2API_PORT=8765\n")
    (data / "preserved").write_text("keep")
    trace = tmp_path / "events"
    live = tmp_path / "running"
    live.write_text(old)

    def stub(name, body):
        exe = binary / name
        exe.write_text("#!/bin/bash\nset -eu\n" + body)
        exe.chmod(0o755)

    stub("git", """
if [[ " $* " == *" fetch "* ]]; then
  echo fetch >>"$TRACE"
  [[ "$*" == *"https://"* ]] || exit 124
  exit 0
fi
exec "$REAL_GIT" "$@"
""")
    stub("systemctl", 'if [[ "$1" == is-active ]]; then exit 3; fi')
    stub("ssh", "exit 124")
    stub("docker", """
case "$*" in
  "compose build "*)
     echo build >> "$TRACE"
     echo "${4#*=}" > "$LIVE.build" ;;
  "compose up "*)
     if [[ -f "$LIVE.rollback" ]]; then
       echo rollback-deploy >> "$TRACE"
       printf '%s' "$OLD" > "$LIVE"
       rm -f "$LIVE.rollback"
     else
       echo deploy >> "$TRACE"
       if [[ "$SCENARIO" != wrong-sha ]]; then cp "$LIVE.build" "$LIVE"; fi
     fi ;;
  "compose "*"ps -q chat2api") echo testcid ;;
  "ps -aq --no-trunc "*"service=video-renderer"*) ;;
  "ps -aq --no-trunc "*"service=chat2api"*) echo 0123456789abcccccccccccccccccccccccccccccccccccccccccccccccccccc ;;
  "inspect --format {{.Image}} 0123456789abcccccccccccccccccccccccccccccccccccccccccccccccccccc") echo sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa ;;
  "inspect --format {{.Image}} {{.State.Running}} 0123456789abcccccccccccccccccccccccccccccccccccccccccccccccccccc") echo "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa true" ;;
  "inspect --format {{.Config.Image}} 0123456789abcccccccccccccccccccccccccccccccccccccccccccccccccccc") echo chat2api:old ;;
  "image inspect --format {{.Id}} sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa") echo sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa ;;
  "image inspect sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"|"image inspect chat2api-rollback-api:previous"|"tag sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa chat2api-rollback-api:previous") ;;
  "image inspect --format {{.Id}} chat2api-rollback-api:previous"|"image inspect --format {{.Id}} chat2api:old") echo sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa ;;
  "tag chat2api-rollback-api:previous chat2api:old")
     echo restore-image >> "$TRACE"
     touch "$LIVE.rollback" ;;
  "stop --timeout "*|"rm -f "*|"kill "*) ;;
  "tag sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa chat2api:old")
     echo restore-image >> "$TRACE"
     touch "$LIVE.rollback" ;;
  "exec 0123456789abcccccccccccccccccccccccccccccccccccccccccccccccccccc python -I -c "*) printf '{"sha":"%s","source":"baked"}\\n' "$(cat "$LIVE")" ;;
  "run --rm --pull never --network none --read-only --cap-drop ALL --security-opt no-new-privileges --entrypoint python sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa -I -c "*) printf '{"sha":"%s","source":"baked"}\\n' "$OLD" ;;
  "exec testcid python -c "*) cat "$LIVE" ;;
  "compose config --services") echo chat2api ;;
  "compose config --format json") echo '{"name":"app-dir","services":{"chat2api":{"image":"chat2api:old"}}}' ;;
  "compose version"|"compose config "*|"ps "*|"compose "*"ps"|"compose "*"logs "*) ;;
  *) echo "unexpected docker command: $*" >&2; exit 90 ;;
esac
""")
    stub("curl", """
while [[ "$1" != "-o" ]]; do shift; done
echo '{"object":"chat2api.version","server":{"runtime_aligned":true,"runtime_version":"1","expected_runtime_version":"1"}}' > "$2"
printf 200
""")
    request = data / "admin-update-request.json"
    if not manual:
        request.write_text(json.dumps(dict(
            request_id="upd_" + "a"*18, repository="b8vipvip/chat2api",
            action="update", use_build_cache=True, version="0.22.901",
        )))
    env = dict(os.environ, APP_DIR=str(work), PATH=str(binary)+":"+os.environ["PATH"],
               SCENARIO=scenario, TARGET=target, REAL_GIT=shutil.which("git"), TRACE=str(trace), LIVE=str(live), OLD=old)
    result = subprocess.run(
        ["bash", str(scripts / "chat2api_server_update_bootstrap.sh")] + (["--bootstrap"] if manual else []),
        env=env, cwd=work, text=True, capture_output=True, timeout=25,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    status = json.loads((data / "admin-update-status.json").read_text())
    events = trace.read_text().splitlines()
    assert events[:4] == ["fetch", "fetch", "fetch", "ci-check"]
    assert events.count("fetch") == 3
    assert not request.exists()
    assert (work / ".env").read_text() == "CHAT2API_PORT=8765\n"
    assert compose.read_text() == compose_source + "# local override\n"
    assert (data / "preserved").read_text() == "keep"
    if not manual:
        assert status["request_id"] == "upd_" + "a"*18
    if expected == 0:
        assert events[4:] == ["image-check", "build", "deploy"]
        assert status["status"] == "succeeded" and status["deployed_commit"] == target
        receipt = json.loads((data / "deployment.json").read_text())
        assert receipt["commit"] == target
        assert receipt["image_preparation"]["source"] == "local-build-cache"
        assert status["deployed_image_source"] == "local-build-cache"
        assert live.read_text().strip() == target
    else:
        assert status["status"] == "failed" and not status["deployed_commit"]
        assert not (data / "deployment.json").exists()
        assert git("rev-parse", "HEAD") == old
        assert live.read_text().strip() == old
        if scenario == "wrong-sha":
            assert events[4:] == ["image-check", "build", "deploy", "restore-image", "rollback-deploy"], result.stdout + result.stderr + repr(status)
            assert status["rollback_succeeded"] is True
        else:
            assert "build" not in events


@pytest.mark.parametrize("status,body", [
    ("302", '{}'), ("200", 'not json'), ("200", '{"object":"other"}'),
    ("200", '{"object":"chat2api.version","server":{"runtime_aligned":false}}'),
])
def test_health_rejects_redirects_and_invalid_contract(tmp_path, status, body):
    source = (ROOT / "scripts" / "chat2api_server_update.sh").read_text()
    wait_health = source[source.index("wait_health() {"):source.index("runtime_sha_for_container() {")]
    result = subprocess.run(["bash", "-c", wait_health + """
curl() {
    while [[ "$1" != "-o" ]]; do shift; done
    echo "$BODY" > "$2"
    printf '%s' "$STATUS"
}
sleep() { :; }
wait_health 8765 1
"""], env=dict(os.environ, STATUS=status, BODY=body), cwd=tmp_path, timeout=5)
    assert result.returncode == 1
